# IMG4 / AMFI 信任缓存接口根因接入方案预研（T-M1-PRE-12）

> **性质**：纯主机源码/二进制取证 + 正式接入设计 + 离线模型测试。**未触碰手机、未修改任何 patch/`series`/编译配置**。
> **XNU pin**：`xnu-11215.81.4`，commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`（`pins/xnu.toml:19`）。下文所有 XNU 文件行号均由 pinned `d4514f0b` 导出树逐行核对（`git show`/`archive` 只读使用，不写共享 bare）。
> **darwin-xnu-build pin**：commit `663906528d1cd5ea8fde7de6f16de73db9511549`（`pins/xnu.toml:27`）。
> **RAPHAEL 编译口径**：CI `kernel.yml` `KERNEL_CONFIG=RELEASE`、`ARCH_CONFIG=ARM64`、`MACHINE_CONFIG=RAPHAEL`（`.github/workflows/kernel.yml:34-37`）。`MACH_ASSERT=False`、`DEVELOPMENT=False`、`DEBUG=False`、`CONFIG_SPTM=False`、`XNU_MONITOR=False`、`PMAP_CS_PPL_MONITOR=False`、`PMAP_CS_INCLUDE_CODE_SIGNING` 未定义（=0）、`CODE_SIGNING_MONITOR=0`（prefix `xnu`）、`CONFIG_MACF=1`、`CONFIG_IMAGEBOOT=1`、`CONFIG_IMAGEBOOT_IMG4` 未定义（=0）、`CONFIG_SECOND_STATIC_TRUST_CACHE=1`、`XNU_HAS_LEGACY_TRUST_CACHE_LOADING=0`、`TRUST_CACHE_INCLUDE_INTERNAL_CODE` 未定义（=0，见 `bsd/sys/trust_caches.h:32-34` 仅 `DEVELOPMENT || DEBUG` 开启）、`CONFIG_IMAGEBOOT_IMG4` 未定义（`core/0001` `MASTER.arm64.raphael` 只列 `config_imageboot` 未列 `config_imageboot_img4`）。`IMG4_RUNTIME_DEFAULT`/`IMG4_RUNTIME_PMAP_CS` 按内核私有宏展开（`makedefs/MakeInc.def:121` 定义 `-DKERNEL_PRIVATE -DXNU_KERNEL_PRIVATE`）。

---

## 0. 结论速览（供施工卡直接引用）

1. **根因确认**：`kernel_bootstrap_thread` 在 `osfmk/kern/startup.c:769` 调 `trust_cache_runtime_init()`，RAPHAEL 走 `bsd/kern/kern_trustcache.c` `#else` 分支（`:438-694`）。`:477` `if (img4if == NULL)` → `:478` `panic("image4 interface not available")`。其后依次检查 `:482` `amfi == NULL` → `:483` `panic("amfi interface not available")`，`:484` `amfi->TrustCache.version < 2` → `:485` `panic("amfi interface is stale: %u", ...)`。pinned `d4514f0b` 全树与本仓补丁/`drivers/`/`boot/` **没有任何** `img4_interface_register()` 或 `amfi_interface_register()` 调用者（只有定义 `libkern/img4/interface.c:12`、`libkern/amfi/amfi.c:8` 与声明 `interface.h:414`、`amfi.h:282`）。`img4if`/`amfi` 初值 `NULL`（`interface.c:6`、`amfi.c:5`）。
2. **任务卡参考行号核对**：任务卡与 PRE-11 给出的 `startup.c:769`（`trust_cache_runtime_init`）、`startup.c:772`（`load_static_trust_cache`）、`kern_trustcache.c:458`（函数起始行）在 pinned `d4514f0b` **全部精确一致**。需修正 PRE-11 细节两处：
   - PRE-11 称 `interface.c:5-19`、`amfi.c:5-15`：实测 `libkern/img4/interface.c` 共 18 行（全局变量 `:6`，`#else` 分支 `:8`，`img4_interface_register` `:11-18`，重复注册 `panic("img4 interface already set")` 在 `:15`）；`libkern/amfi/amfi.c` 共 14 行（全局变量 `:5`，`amfi_interface_register` `:7-14`，重复注册 `panic("AppleMobileFileIntegrity interface already set")` 在 `:11`）。
   - `trustCacheInitializeRuntime` 虽然不调用任何外部函数回调，但其第 6 个实参 `IMG4_RUNTIME_DEFAULT`（`kern_trustcache.c:494`）在 `XNU_KERNEL_PRIVATE` 下展开为 **`(img4if->i4if_v7.runtime_default)`**（`EXTERNAL_HEADERS/img4/runtime.h:995`），因此会**再解引用一次 `img4if` 读取 `i4if_v7.runtime_default` 数据指针**，并存入 `trust_cache_rt->image4RT`（`API.h:49`）。所以 `img4if` 不能只给非 NULL 野指针，必须指向完整可读的 `img4_interface_t` 常量结构体。
3. **只读保护链**：`SECURITY_READ_ONLY_LATE` 编译期落 `__DATA,__const`（`libkern/libkern/section_keywords.h:45,48,78`），链接期经 `-Wl,-rename_section,__DATA,__const,__DATA_CONST,__const`（`makedefs/MakeInc.def:878`，另 `:788`）并入 `__DATA_CONST`，Mach-O 段保护设为 `r--`（`-Wl,-segprot,__DATA_CONST,r--,r--`，`MakeInc.def:879`）。运行期在 `machine_lockdown()`（`startup.c:794` → `osfmk/arm64/machine_routines.c:548,561`）→ `arm_vm_prot_finalize()`（`osfmk/arm64/arm_vm_init.c:1649`）内执行 `arm_vm_page_granular_RNX(segDATACONSTB, segSizeDATACONST, ARM64_GRANULE_ALLOW_BLOCK)`（**`arm_vm_init.c:1750`**，`dsb`+`tlb` flush `:1752-1753`）才把 `__DATA_CONST` 页表权限收紧为只读。**注册必须早于 `trust_cache_runtime_init`（`:769`），并满足 `register_stage < trust_cache_runtime_init_stage < machine_lockdown_ro_stage`**。
4. **M1 实际回调解引用结论**：在 M1 目标路径（`kernel_bootstrap` → `trust_cache_runtime_init` → `load_static_trust_cache` → `machine_lockdown` → `bsd_init` → `net_init_run()`）上，**解引用的函数回调数量为 0**；只读数据字段为 `img4if`（指针本身）、`amfi`（指针本身）、`amfi->TrustCache.version`（`uint32_t`）与 `img4if->i4if_v7.runtime_default`（数据指针，只存入 `trust_cache_rt->image4RT`，XNU 非 SPTM/PPL 代码从不解引用 `image4RT`，已 grep 证实）。
5. **推荐方案（方案 A，内建真实模块级信任缓存运行时 + 保守密码学拒绝）**：新增独立补丁 `core/0010-builtin-trust-runtime-interfaces.patch`（若施工时主线已先合入另一个 `core/0010` 则顺延为 `core/0011-builtin-trust-runtime-interfaces.patch`，编号一律以 `tools/xnu-tree export` 输出为准，配套 `.patch.license`），只新增 `libkern/amfi/raphael_trust_runtime.c` 并在 `libkern/conf/files`（在 `:112` `libkern/amfi/amfi.c standard` 后）加一行 `libkern/amfi/raphael_trust_runtime.c standard`；**不改 `startup.c`、`kern_trustcache.c`、`core/0001`、`modules.toml`、`link/0001`**。在文件内用 `STARTUP(CODESIGNING, STARTUP_RANK_SECOND, raphael_trust_if_register_startup)` 注册（子系统 11、`STARTUP_RANK_SECOND=1`，紧随 `cs_init` 的 rank FIRST 之后，在 `startup.c:453` `kernel_startup_initialize_upto(STARTUP_SUB_OSLOG)` 内先于所有 OSLOG 回调执行），调原生 `img4_interface_register()` 与 `amfi_interface_register()`。`amfi.TrustCache.version = TRUST_CACHE_INTERFACE_VERSION`（`3u`，`amfi.h:131`），`img4if.i4if_version = IMG4_INTERFACE_VERSION`（`20u`，`interface.h:58`）。所有 `loadModule`/`query`/`queryGet*`/`get*`/`checkRuntimeForUUID` 均为对真实链表与真实模块字节的 `REAL_LOAD`/`REAL_QUERY`；无 AppleImage4 密码学验证能力的 `load` 与无 DER 提取器的 `extractModule` 返回 `kTCReturnUnsupported`（`SAFE_FAIL_UNSUPPORTED`），绝不返回 `kTCReturnSuccess`；`OSEntitlements` 查询/调整全部 fail-closed 返回 `KERN_DENIED`/`KERN_NOT_FOUND`（调用方映射为 `false`/`NULL`/`EPERM`），绝不授予权限。

---

## 1. 接口结构与全局变量精确定义（pinned 实测）

### 1.1 `img4_interface_t` 与 `img4if`

**版本与类型定义**（`libkern/libkern/img4/interface.h`）：

- `IMG4_INTERFACE_VERSION` = `(20u)`（`:58`）。
- `img4_retired_t` = `typedef const void *img4_retired_t;`（`:65`）——用于 12 个已退役字段（见下），是数据指针槽而非可调函数指针。
- 顶层结构体 `typedef struct _img4_interface { ... } img4_interface_t;`（`:222-391`）：
  - `const uint32_t i4if_version;`（`:223`）：实现所支持的接口版本，用于构建/运行期版本门（`kern_trustcache.c:803` 检查 `< 15`）。
  - 10 个顶层退役槽（`:224-233`）：`i4if_init`、`i4if_set_nonce`、`i4if_get_trusted_payload`、`i4if_get_trusted_external_payload`、`i4if_destroy`、`i4if_payload_init`、`i4if_payload_destroy`、`i4if_environment_platform`、`i4if_environment_reserved`、`i4if_environment_trust_cache`。
  - 版本子结构 `i4if_v1` 至 `i4if_v20`（`:234-390`）。全字段清单、类型与本设计语义分类见 §3.4 表。

**全局变量与注册函数**（`libkern/img4/interface.c`）：

```c
#if defined(SECURITY_READ_ONLY_LATE)
SECURITY_READ_ONLY_LATE(const img4_interface_t *) img4if = NULL;   /* :6 */
#else
const img4_interface_t *img4if = NULL;                            /* :8 */
#endif
void img4_interface_register(const img4_interface_t *i4)           /* :11-18 */
{
    if (img4if) {                                                 /* :14 */
        panic("img4 interface already set");                      /* :15 */
    }
    img4if = i4;                                                  /* :17 */
}
```

- 重复注册**直接 panic**（不覆盖旧值），因此注册函数本身必须保证只执行一次；若未来真有 AppleImage4 kext 再次调 `img4_interface_register` 也会 panic 暴露冲突，而非静默替换。
- 头文件声明与约束说明：`interface.h:399` `extern const img4_interface_t * img4if;`，`:402-414` 注释明确 `This routine may only be called once and must be called before late-const has been applied to kernel memory`。
- 编译入口：`libkern/conf/files:109` `libkern/img4/interface.c standard` 恒编入内核。

### 1.2 `amfi_t`、`TrustCacheInterface_t`、`OSEntitlementsInterface_t` 与 `amfi`

**常量**（`libkern/libkern/amfi/amfi.h`）：

- `KERN_AMFI_INTERFACE_VERSION` = `6`（`:36`）：这是 AMFI kext 接口总线版本宏，**`amfi_t` 顶层并没有 `version` 字段**，不要把 6 或 1 错填进 `TrustCache.version`。
- `KERN_AMFI_SUPPORTS_DATA_ALLOC` = `2`（`:37`）。
- `OSENTITLEMENTS_INTERFACE_VERSION` = `1u`（`:66`），`KERN_AMFI_SUPPORTS_OSENTITLEMENTS_API` = `1`（`:65`）。
- `KERN_AMFI_SUPPORTS_TRUST_CACHE_API` = `1`（`:130`），**`TRUST_CACHE_INTERFACE_VERSION` = `3u`（`:131`）** —— 这就是 `amfi->TrustCache.version` 应取的常量。

**`TrustCacheInterface_t`**（`amfi.h:217-235`）：

- `uint32_t version`（`:218`）。
- v1 起字段（`:219-227`）：
  - `loadModule`（`loadModule_t`，`:145-151`）：`(TrustCacheRuntime_t *runtime, const TCType_t type, TrustCache_t *trustCache, const uintptr_t dataAddr, const size_t dataSize) -> TCReturn_t`。用于无需单独验签的原始模块（static/engineering/legacy）装入。
  - `load`（`load_t`，`:153-161`）：`(TrustCacheRuntime_t *runtime, TCType_t type, TrustCache_t *trustCache, const uintptr_t payloadAddr, const size_t payloadSize, const uintptr_t manifestAddr, const size_t manifestSize) -> TCReturn_t`。语义要求对 payload 和 manifest 做 **image4 签名验证**后加载（`API.h:88-92`）。
  - `query`（`query_t`，`:169-174`）：`(const TrustCacheRuntime_t *runtime, TCQueryType_t queryType, const uint8_t CDHash[kTCEntryHashSize], TrustCacheQueryToken_t *queryToken) -> TCReturn_t`。
  - `getCapabilities`（`getCapabilities_t`，`:187-190`）：`(const TrustCache_t *trustCache, TCCapabilities_t *capabilities) -> TCReturn_t`。
  - `queryGetTCType`（`:192-195`）、`queryGetCapabilities`（`:197-200`）、`queryGetHashType`（`:202-205`）、`queryGetFlags`（`:207-210`）、`queryGetConstraintCategory`（`:212-215`）：均从 `const TrustCacheQueryToken_t *queryToken` 读出匹配项属性到输出指针，返回 `TCReturn_t`。
- 自接口版本 3 起字段（`:229-234`）：
  - `constructInvalid`（`:133-137`）：`(TrustCache_t *trustCache, const uint8_t *moduleAddr, size_t moduleSize) -> TCReturn_t`（构造 `kTCTypeInvalid` 包装对象，不验签、不入运行时信任列表）。
  - `checkRuntimeForUUID`（`:139-143`）：`(const TrustCacheRuntime_t *runtime, const uint8_t checkUUID[kUUIDSize], const TrustCache_t **trustCacheRet) -> TCReturn_t`。
  - `extractModule`（`:163-167`）：`(TrustCache_t *trustCache, const uint8_t *dataAddr, size_t dataSize) -> TCReturn_t`（从 img4 文件中提取 TC 模块但不验签，标 `kTCTypeInvalid`）。
  - `getModule`（`:176-180`）：`(const TrustCache_t *trustCache, const uint8_t **moduleAddrRet, size_t *moduleSizeRet) -> TCReturn_t`。
  - `getUUID`（`:182-185`）：`(const TrustCache_t *trustCache, uint8_t returnUUID[kUUIDSize]) -> TCReturn_t`。

**`OSEntitlementsInterface_t`**（`amfi.h:115-125`）：

- `uint32_t version`（`:116`）；8 个回调（`:117-124`）：
  - `adjustContextWithMonitor`（`kern_return_t (void*, const CEQueryContext_t, const void *monitor_sig_obj, const char *identity, const uint32_t code_signing_flags)`，`:68-74`）。
  - `adjustContextWithoutMonitor`（`kern_return_t (void*, struct cs_blob *)`，`:76-79`）。
  - `queryEntitlementBoolean`（`(const void *os_entitlements, const char *name) -> kern_return_t`，`:81-84`）、`queryEntitlementBooleanWithProc`（`(const proc_t, const char *) -> kern_return_t`，`:86-89`）。
  - `queryEntitlementString`（`:91-95`）、`queryEntitlementStringWithProc`（`:97-101`）：`(…, const char *name, const char *value) -> kern_return_t`。
  - `copyEntitlementAsOSObject`（`:103-107`）、`copyEntitlementAsOSObjectWithProc`（`:109-113`）：`(…, const char *name, void **out) -> kern_return_t`。

**顶层 `amfi_t` 与全局 `amfi`**（`amfi.h:239-259`、`libkern/amfi/amfi.c`）：

- `amfi_t` 字段（`:240-258`）：`OSEntitlements_invalidate`（`void (*)(void*)`，`:240`）、`OSEntitlements_asdict`（`void* (*)(void*)`，`:241`）、`OSEntitlements_query`（`CEError_t (*)(void*, uint8_t[20], CEQuery_t, size_t)`，`:242`；`CEQuery_t` 为 16 字节查询结构，`CEError_t` 为 `const struct CEError *` 不透明指针，`CoreEntitlements/Errors.h`）、`OSEntitlements_get_transmuted`（`bool (*)(void*, const CS_GenericBlob **)`，`:243`）、`OSEntitlements_get_xml`（`bool (*)(void*, CS_GenericBlob **)`，`:244`）、`CoreEntitlements`（**按值内嵌** `coreentitlements_t CoreEntitlements`，`:245`，结构含函数指针与 `kNoError` 等常量字段，`CoreEntitlements/CoreEntitlementsPriv.h:30-62`）、`get_legacy_profile_exemptions`（`bool (*)(const uint8_t **, size_t *)`，`:246`）、`get_udid`（`bool (*)(const uint8_t **, size_t *)`，`:247`）、`query_context_to_object`（`void* (*)(CEQueryContext_t)`，`:248`），随后是 `TrustCache`（`amfi.h:252`）与 `OSEntitlements`（`:257`）。
- 注意：`CoreEntitlements` 结构体里的 `kNoError` 字段类型是 `CEError_t`（指针），若零初始化则为 `NULL`；因为 RAPHAEL 上所有 `amfi->CoreEntitlements` 解引用都在 `#if PMAP_CS_INCLUDE_CODE_SIGNING`（=0）内被预处理器剔除，M1 不会触碰。推荐实现仍可对 `CoreEntitlements` 采用 `{0}` 并在新文件中加编译期防误开断言（见 §3.3）。
- 全局与注册（`libkern/amfi/amfi.c`）：
  - `:5` `SECURITY_READ_ONLY_LATE(const amfi_t *) amfi = NULL;`
  - `:8-14` `amfi_interface_register(const amfi_t *mfi)`：`:10` `if (amfi)` → `:11` `panic("AppleMobileFileIntegrity interface already set")`，`:13` `amfi = mfi;`。
  - `amfi.h:267` `extern const amfi_t * amfi;`；`:277-278` 注释明确必须在 late-const 只读前调用。
  - 编译入口：`libkern/conf/files:112` `libkern/amfi/amfi.c standard` 恒编入内核。

### 1.3 段属性与 `__DATA_CONST` 只读保护时机（证明注册截止点）

完整证据链（pinned 实测）：

1. **宏到 section**：`libkern/libkern/section_keywords.h:45` `#define SECURITY_SEGMENT_SECTION_NAME "__DATA,__const"`，`:48` `#define __security_const_late __attribute__((section(SECURITY_SEGMENT_SECTION_NAME)))`，`:50`（`SECURITY_READ_ONLY_LATE` 定义处在 `:78`，展开为 `_t __security_const_late __attribute__((used))`）。所以 `img4if`（`interface.c:6`）和 `amfi`（`amfi.c:5`）两个指针变量本身都落在 `__DATA,__const`，初始化为 `NULL` 写在镜像静态数据中；此外 `kern_trustcache.c` 的 `trust_cache_rt_storage`（`:450`）、`trust_cache_rt`（`:451`）、`trust_cache_mut_rt`（`:455` 指针本身）、`trust_cache_static_init`（`:985`）、`trust_cache_static_loaded`（`:986`）、`trust_cache_static0`（`:987`）、`trust_cache_static1`（`:990`）也全是 `SECURITY_READ_ONLY_LATE`。
2. **链接期改名与初始段权限**：`makedefs/MakeInc.def:878` `-Wl,-rename_section,__DATA,__const,__DATA_CONST,__const`（`:788` 另一分支同样规则），`:879` `-Wl,-segprot,__DATA_CONST,r--,r--`（`:789` 同）。故最终二进制中 `img4if`、`amfi` 位于 `__DATA_CONST,__const`；但启动早期页表映射在 `arm_vm_prot_finalize` 之前仍允许内核写入（`osfmk/arm/pmap/pmap.c:2516` 注释说明这些权限到 `arm_vm_prot_finalize()` 才收紧）。CI `kernel.macho` 段表含 `__DATA_CONST`（PRE-11 §3.2.3 已实测确认）。
3. **运行期权限收紧点**：
   - `osfmk/kern/startup.c:793` `kernel_bootstrap_log("machine_lockdown");` → `:794` `machine_lockdown();`（在 `kernel_bootstrap_thread` 中，注释 `:792` 明写 `/* No changes to kernel text and rodata beyond this point. */`）。
   - `osfmk/arm64/machine_routines.c:548` `machine_lockdown(void)` → `:561` `arm_vm_prot_finalize(PE_state.bootArgs);`（RAPHAEL `CONFIG_SPTM=0` 跳过 `:574+` SPTM 分支，`KERNEL_INTEGRITY_WT/KTRR/CTRR` 均为 0）。
   - `osfmk/arm64/arm_vm_init.c:1649` `arm_vm_prot_finalize(boot_args * args __unused)`：
     - `:1684` `ml_static_mfree(phystokv(segBOOTDATAB - gVirtBase + gPhysBase), segSizeBOOTDATA)` 释放 `__BOOTDATA`（`STARTUP` 回调描述符表所在的 `__BOOTDATA,__init_entry_set` 也在此释放，`osfmk/kern/startup.h:163`）。
     - **`:1750` `arm_vm_page_granular_RNX(segDATACONSTB, segSizeDATACONST, ARM64_GRANULE_ALLOW_BLOCK);`** 将 `__DATA_CONST` 整段映射改为只读（RNX），`:1752` `__builtin_arm_dsb(DSB_ISH);`、`:1753` `flush_mmu_tlb();` 刷新 TLB。此后任何写 `img4if`、`amfi` 指针本身或 `trust_cache_rt` 字段的指令都会触发写保护数据异常。
4. **推论**：`img4_interface_register()` 与 `amfi_interface_register()` 写入的是 `img4if`/`amfi` 指针变量（位于 `__DATA_CONST`），故**最迟必须在 `startup.c:794` `machine_lockdown()` 之前完成**；而 `trust_cache_runtime_init()` 自己还要 `memset` 写 `__DATA_CONST` 中的 `trust_cache_rt_storage`（`API.h:37`），所以它自己也必须早于 `:794`——pinned 把它放在 `:769` 正是这个原因。
   - 若误选 `STARTUP(LOCKDOWN, ...)`（`STARTUP_SUB_LOCKDOWN = ~0u`，`startup.h:81`）：它在 `startup.c:774` `kernel_startup_initialize_upto(STARTUP_SUB_LOCKDOWN)` 才执行，**晚于 `:769` 的 `trust_cache_runtime_init`**，虽然早于 `:794` `machine_lockdown` 也照样 panic！
   - 推荐方案选 `STARTUP(CODESIGNING, STARTUP_RANK_SECOND, ...)`（子系统 11，rank 1）：在 `startup.c:453` `kernel_startup_initialize_upto(STARTUP_SUB_OSLOG)` 内部迭代执行（`kernel_startup_initialize_upto` 遍历排序后 `cur->subsystem <= upto` 的条目，`startup.c:403-412`；`qsort` 在 `startup.c:279` 完成排序）。既早于 `trust_cache_runtime_init`（`:769`）约 316 行源代码距离，又早于 OSLOG（子系统 12，含当前主线正在调试的 `oslog_init_firehose`）全部回调——即便主线下一步修好 firehose 立即冲到 trust cache，接口也已就绪。该函数体只做纯内存指针/常量写与两个 register 调用，不分配内存、不拿锁、不需要中断，可在 `kernel_bootstrap` 早期安全执行。

### 1.4 本仓构建链事实（新 C 文件如何真正编译进 `kernel.macho`）

**CI 编译内核走的是 XNU 原生 Makefile 体系（经 darwin-xnu-build `build.sh` 包装），不是仓外手工 clang 编 `.o` 列表**：

1. `.github/workflows/kernel.yml:76` 执行 `./tools/xnu-tree sync kernel-ci/dxb/xnu --cache research/xnu`；`tools/xnu-tree:571-594` 先跑 `kernel/setup/*` 钩子（`:495-511`），再对 `kernel/patches/xnu-11215.81.4/series` 逐项 `git am --no-3way`（`:578-591`）应用全部补丁。故新补丁里的 C 文件和 `libkern/conf/files` 修改会落在 `kernel-ci/dxb/xnu` 工作树内。
2. `kernel.yml:79-80` 浅拉取历史 tag `xnu-8796.101.5` 与 `xnu-10063.121.3`；随后 `kernel.yml:153-162` 在 `kernel-ci/dxb` 下运行 `bash build.sh`，把 `EXTERNAL_MODULE_OBJECTS` 环境变量传给构建。
3. pinned dxb `build.sh`（`66390652`）行为：
   - `patches()`（`build.sh:426-482`）：对 `MACOS_VERSION=15.3` 选择 `PATCH_DIR=patches/15.0`（`:451`），先执行 `patches/15.0/*.sh`（`:465-470`，含 **`restore_files.sh`**：`restore_files_from_tag xnu-8796.101.5 EXTERNAL_HEADERS/TrustCache` 恢复 `API.h`/`RawTypes.h`/`Types.h`/`TypesConfig.h`/`Return.h` 五个头文件；`restore_files_from_tag xnu-10063.121.3 iokit/DriverKit`），再 `git apply` `patches/15.0/*.patch`（`:472-480`）。
   - **注意恢复出来的 `API.h` 版本**：是 `xnu-8796.101.5` 版本的 `TrustCache/API.h`（不是现代 KDK 里带 `trustCacheLoadModuleRange` 的新版）。其 `trustCacheInitializeRuntime` 为 `:28-50` 的 `static inline`（6 参数：`runtime, mutableRT, allowSecondStaticTC, allowEngineeringTC, allowLegacyTC, image4RT`），函数原型为旧签名（如 `trustCacheLoadModule` 第 5 参 `const uintptr_t dataAddr` 而非指针——`amfi.h:145-185` 的回调 typedef 也用 `uintptr_t`/`const uint8_t*`，与 `amfi.h` 自身保持一致即可，`amfi.h:129` `#include <TrustCache/API.h>` 在 CI 已通过 L3 编译）。`API.h` 只声明 `trustCacheLoad`/`trustCacheQuery` 等外部函数原型而**不定义它们**；XNU 内全部信任缓存操作都通过 `amfi->TrustCache.*` 函数指针间接调用，grep pinned 全树 `.c` 无任何对 `trustCacheQuery`/`trustCacheLoadModule` 直接调用，`kernel.macho` 也不需要链接外部 `libTrustCache` 库符号。
   - `build_xnu()`（`build.sh:696-735`）：非 JSONDB 分支在 `:732` `cd "${SRCROOT}"`（即 patched XNU 根目录）执行 `make install -j8 ... TARGET_CONFIGS="$KERNEL_CONFIG $ARCH_CONFIG $MACHINE_CONFIG"`（即 `RELEASE ARM64 RAPHAEL`）。产物 `kernel-ci/dxb/build/xnu.obj/kernel.release.raphael` 被 `kernel.yml:172-173` 复制为 `out/kernel.macho`。
4. **新 C 文件进入编译的确切机制**：
   - `libkern/Makefile` 本身只设 `COMP_SUBDIRS = conf` 并 include `MakeInc_rule`/`MakeInc_dir`（`libkern/Makefile:20-23`），**不负责罗列 `.c` 文件**。
   - `libkern/conf/Makefile:14-26` 把 `files`、`files.arm64`（存在则含机器相关 `Makefile`）列为依赖（`:16` `DOCONFDEPS`），在 `:24-26` 调 `$(SRCROOT)/SETUP/config/doconf ... -d $(TARGET)/release -s $(SOURCE)` 从 `libkern/conf/Makefile.template`（含 `%OBJS`/`%CFILES`/`%CXXFILES` 占位符）+ `files` 生成 `$(OBJROOT)/.../libkern/.../Makefile`，再 `-f` 该生成 Makefile 执行 `build_all`（`:28-40`）。
   - 直接先例：`core/0002` 新增大量 HFS `.c` 文件时，同时改 `bsd/conf/Makefile.template` 只是为它们加特殊 `-include raphael_hfs_compat.h` 编译选项（`core/0002` 前 30 行）；真正把文件加入编译的是 `bsd/conf/files` 的 `bsd/raphael_hfs/... optional raphael_hfs` 条目（`core/0002:41` 起，`core/0003` 继续追加 `bsd/dev/raphael_ufs_root.c optional raphael_hfs`）。普通无特殊 CFLAGS 的内核 C 文件只需 `conf/files` 一行 `standard`（如 `libkern/conf/files:109,112`）。
   - 头文件路径：`makedefs/MakeInc.def:1009` `INCFLAGS_EXTERN = -I$(SRCROOT)/EXTERNAL_HEADERS`（恢复后的 `TrustCache/API.h`、已有 `img4/firmware.h` 由此找到），`MakeInc.def:1015` 包含 `INCFLAGS_IMPORT`（各 component 导出头 `$(OBJROOT)/EXPORT_HDRS/<comp>`）；`libkern` 下的 `amfi.c:3` 就用 `<libkern/amfi/amfi.h>`、`kern_trustcache.c:36-37,45` 就用 `<libkern/img4/interface.h>`、`<libkern/amfi/amfi.h>`、`<TrustCache/API.h>`，同放 `libkern` 组件的新 `.c` 享有相同 `INCFLAGS`。`MakeInc.def:121` 全局 `DEFINES` 已带 `-DXNU_KERNEL_PRIVATE -DKERNEL_PRIVATE`。
   - **不需要改 `libkern/Makefile` 或 `bsd/Makefile`**，也**不需要改 `config/MASTER` 或 `config/MASTER.arm64.raphael`**（用 `standard` 而非新 `optional` 选项可避免改 `core/0001` 的 MASTER 文件）。内部符号全部 `static` 或仅文件内引用（注册函数通过 `STARTUP` 宏取地址，无需导出符号），不触碰 `config/RAPHAEL.unavailable.exports` 或 `kernel/manifest.py` 外部对象清单。

---

## 2. 全树 `img4if` 与 `amfi` 消费方清单与 M1 可达性

### 2.1 直接解引用与宏间接解引用完整枚举

grep 覆盖 pinned 全树 `.c/.cpp/.h`（排除 `tests/` 与 `EXTERNAL_HEADERS/img4` 内宏定义自身），`img4if` 的间接读取全部来自 `EXTERNAL_HEADERS/img4/*.h` 中以 `img4if->` 定义的 **106 个宏**（`IMG4_CHIP_*`、`IMG4_FIRMWARE_*`、`img4_firmware_*`、`img4_chip_*`、`img4_image_*`、`img4_get_*`、`IMG4_RUNTIME_*`、`img4_runtime_*`、`IMG4_NONCE_DOMAIN_*` 等）。全树非头文件宏展开点只有 4 个 `.c` 文件（另加 `bsd/sys/code_signing.h:170,174` 的 inline helper）：

| 文件:行号 | 解引用/调用表达式 | 预处理器门控（RAPHAEL 值） | 外层函数与 M1 可达性 |
| --- | --- | --- | --- |
| `bsd/kern/kern_trustcache.c:477,478` | `if (img4if == NULL)` → `panic("image4 interface not available")` | `#else`（非 SPTM 非 PPL）恒编 | `trust_cache_runtime_init`（`startup.c:769`）：**M1 必达**（当前必 panic） |
| `bsd/kern/kern_trustcache.c:494` | `IMG4_RUNTIME_DEFAULT` = `(img4if->i4if_v7.runtime_default)`（`runtime.h:995`） | `#else` 恒编，`XNU_KERNEL_PRIVATE` 成立 | `trust_cache_runtime_init` 调 `trustCacheInitializeRuntime` 实参求值：**M1 必达**，只读数据指针字段并写入 `trust_cache_rt->image4RT`，不调用 `img4if` 回调 |
| `bsd/kern/kern_trustcache.c:323` | `IMG4_RUNTIME_PMAP_CS`（`img4if->i4if_v7.runtime_pmap_cs`） | `#elif PMAP_CS_PPL_MONITOR`（RAPHAEL=0） | PPL `trust_cache_runtime_init`：**不编译** |
| `bsd/kern/kern_trustcache.c:803` | `if (img4if->i4if_version < 15)` | 无门控恒编 | `load_trust_cache_with_type`（`:751`）：M1 无调用者；用户 `load_trust_cache` 或 kext 调 `load_trust_cache*` 时可达（且仅在 `img4_ext_manifest_len == 0` 分支 `:802`） |
| `bsd/kern/kern_trustcache.c:811,819` | `img4_get_payload`（`img4if->i4if_v15.get_payload`，`4xnu.h:75`）、`img4_get_manifest`（`img4if->i4if_v15.get_manifest`，`4xnu.h:45`） | 无门控恒编 | 同上 `load_trust_cache_with_type` 内嵌 manifest 提取分支：M1 不可达，后续动态加载 trust cache 可达 |
| `osfmk/kern/kern_codesigning.c`（即 `bsd/kern/code_signing/xnu.c`）`:202,218,236,268,312` | `IMG4_RUNTIME_PMAP_CS->i4rt_*`（`img4if->i4if_v7.runtime_pmap_cs` 的字段/回调）与 `img4_runtime_execute_object`/`copy_object`（`i4if_v11` 回调） | `#if !CODE_SIGNING_MONITOR`（`xnu.c:43`，RAPHAEL 为真，**已编译**） | `xnu_image4_set_nonce`/`roll_nonce`/`copy_nonce`/`execute_object`/`copy_object`（`xnu.c:192-321`）← `kernel_image4_*` 包装（`kern_codesigning.c:1402-1442`）：**全 pinned 树无 C 调用者**（导出 KPI 供 AMFI kext 使用），M1 不可达。注意这里会解引用 `runtime_pmap_cs` 二级指针，因此推荐设计让 `runtime_pmap_cs` 也指向非 NULL 的安全失败 runtime 结构体（见 §3.4） |
| `bsd/kern/imageboot.c:838,846,847,854` | `img4_firmware_new_from_vnode_4xnu(IMG4_RUNTIME_DEFAULT,...)` 及 `attach_manifest`/`evaluate`/`destroy` | `#if CONFIG_IMAGEBOOT_IMG4`（`imageboot.c:771`；RAPHAEL `MASTER.arm64.raphael` 无 `config_imageboot_img4`，**=0 不编译**） | img4 认证 ticket 检查函数：RAPHAEL **不编译**（若未来开启需先给真验签能力） |
| `bsd/sys/code_signing.h:170,174` | `IMG4_RUNTIME_OBJECT_SPEC_SUPPLEMENTAL_ROOT` / `LOCAL_POLICY`（`i4if_v11`/`i4if_v18` 数据指针） | `#ifdef KERNEL_PRIVATE` + `#if XNU_KERNEL_PRIVATE` | `image4_get_object_spec_from_index`（`code_signing.h:162`）：仅被 `xnu.c:257,292` 调用，随上面 `kernel_image4_*` KPI 才可达，M1 不可达 |

**直接读取 `amfi` / `amfi->...` 全量清单**（含未门控但运行时仅特定条件才进入的点）：

| 位置（pinned 行号） | 解引用字段 | 条件编译 / 运行条件 | M1（至 `net_init_run`）可达性 |
| --- | --- | --- | --- |
| `kern_trustcache.c:482-486`（另 SPTM `:103-107`、PPL `:311-315` 不编译） | `amfi`、`amfi->TrustCache.version` | `#else` | **M1 必达**：纯指针与 `version` 数据字段读取（`< 2` panic），不调回调 |
| `kern_trustcache.c:534`（`xnu_load_trust_cache`） | `amfi->TrustCache.load` | `#else` | 仅 `load_trust_cache_with_type`（`:873`）调用（需非 static/engineering/legacy 类型且通过 entitlement 检查）；M1 无调用者 |
| `kern_trustcache.c:586` | `amfi->TrustCache.loadModule` | `#if XNU_HAS_LEGACY_TRUST_CACHE_LOADING`（=0） | **RAPHAEL 不编译**（走 `:615` `panic("legacy trust caches are not supported on this platform")` 分支，不碰 `amfi`） |
| `kern_trustcache.c:636` | `amfi->TrustCache.query` | `#else`（`xnu_query_trust_cache`，`:620-656`） | 经 `query_trust_cache`（`:927,944`）→ 仅 `vm_unix.c:1294`、`pmap.c:14219,14265` 调用（见下），M1 不可达 |
| `kern_trustcache.c:664,673` | `amfi->TrustCache.version < 3`、`checkRuntimeForUUID` | `#else`（`xnu_check_trust_cache_runtime_for_uuid`） | 经 `check_trust_cache_runtime_for_uuid`（`:697`）：树内无 C 调用者，导出 KPI，M1 不可达 |
| `kern_trustcache.c:1040` | `amfi->TrustCache.version < 1` | `load_static_trust_cache` | **M1 必达**（`:772`）：`version=3` 时跳过 return，只读 `version` 整数 |
| `kern_trustcache.c:1133` | `amfi->TrustCache.loadModule` | `load_static_trust_cache` 循环内，仅当 ADT `TrustCache` 段非空 | RAPHAEL 默认 ADT 无该属性 → 走 `:1070` 返回，**M1 不会调用**。若未来 ADT 注入非空段：静态模块 `i=0` 失败会 panic（`:1144`） |
| `kern_trustcache.c:1190,1199,1204` | `version < 2`、`getCapabilities`（`:1204` 受 `CONFIG_SECOND_STATIC_TRUST_CACHE=1`） | `static_trust_cache_capabilities`（`:1162`） | 树内无 C 调用者（导出 KPI）；且要求 `trust_cache_static_init == true` 否则 `:1175` panic。M1 不可达 |
| `bsd/vm/vm_unix.c:1294,1296` | `query_trust_cache(kTCQueryTypeAll,...)` → `amfi->TrustCache.queryGetTCType` | `#if XNU_TARGET_OS_OSX && defined(__arm64__)`（RAPHAEL 为真） | `shared_region_map_and_slide_setup`（`:1065` 起）：映射 dyld shared cache 文件时（launchd/用户态 `shared_region` 映射阶段）。**在 `net_init_run` 之后** |
| `bsd/kern/kern_cs.c:514`（`csblob_invalidate_flags`，`:502`） | `amfi->OSEntitlements_invalidate` | 无 `amfi` NULL 检查，仅 `if (csblob->csb_entitlements != NULL)`（`:513`） | 仅当某 cs_blob 已有非空 `csb_entitlements` 被失效时（用户进程代码签名/`csops` 路径）；M1 无 |
| `bsd/kern/kern_cs.c:739-742`（`csblob_entitlements_dictionary_copy`，`:734`） | `if (!amfi) panic("CoreEntitlements: missing AMFI bridge\n")`；`amfi->OSEntitlements_asdict` | `csb_entitlements` 非 NULL 才走到 | 注意 pinned `:740` 是 **`panic` 而非返回 NULL**！调用来自 entitlement 查询/`csops`/`ubc` 路径，M1 不可达 |
| `bsd/kern/kern_proc.c:3431`、`:3463,3467` | `OSEntitlements_get_xml`、`OSEntitlements_get_transmuted` | `csops_internal`（`:3226`）内 `CS_OPS_*` 分支；`:3463` 有 `if (amfi && ...)` 前置判断但只保护 `amfi` 指针不保护子函数指针非空 | `csops` 用户系统调用，M1 不可达（推荐实现给非空保守函数指针防呆） |
| `bsd/kern/ubc_subr.c:3952`（`cs_blob_cleanup`） | `amfi->OSEntitlements_invalidate` | `blob->csb_entitlements != NULL` | cs_blob 析构时（vnode/exec 失败清理），M1 无代码签名 blob 解析则不触发 |
| `bsd/kern/ubc_subr.c:4437` | `amfi->OSEntitlements.adjustContextWithMonitor` | `#if CODE_SIGNING_MONITOR` | RAPHAEL=0 **不编译** |
| `bsd/kern/ubc_subr.c:4460` | `amfi->OSEntitlements.adjustContextWithoutMonitor` | `accelerate_entitlement_queries`（`:4416`）末尾 | 代码签名 blob entitlement 加速/调整（用户二进制 exec/mmap 带 entitlement blob 时）。返回非 `KERN_SUCCESS` → 函数 `return EPERM`（`:4464-4468`）fail-closed。M1 不可达（M1 无 execve）；注意其上方 `:4456` `assert(ret == KERN_NOT_SUPPORTED)` 在 `MACH_ASSERT=False` 下为空宏不 panic |
| `iokit/bsddev/IOKitBSDInit.cpp:1572`（`IOTaskHasStringEntitlement`，`:1560`）、`:1603`（`IOTaskHasEntitlement`，`:1591`）、`:1636`（`IOTaskGetEntitlement`，`:1621`） | `amfi->OSEntitlements.queryEntitlementStringWithProc`、`queryEntitlementBooleanWithProc`、`copyEntitlementAsOSObjectWithProc` | `:1567`、`:1598`、`:1631` 先检查 `task == kernel_task` 或参数 NULL 直接 `return false/NULL` | **kernel_task 调用即使 `amfi==NULL` 也提前返回不碰 `amfi`**；非 kernel_task（用户进程 task 或 syscall 当前 task 非 kernel_task）才解引用 `amfi->OSEntitlements.*`。调用者遍布 `IOCurrentTaskHas*Entitlement`（`in_pcb.c:646`、`vfs_syscalls.c` 等 syscall、`thread_act.c:138` 等），均在用户 syscall/trap/MIG 上下文，M1 `bsd_init` 内核线程上下文全部 `task == kernel_task` 或不调用 |
| `iokit/Kernel/IOUserClient.cpp:1561` | `amfi->OSEntitlements.copyEntitlementAsOSObjectWithProc` | `IOUserClient::clientHasPrivilege`（`:1416`） | 用户进程打开 IOKit user client 判权限时，M1 无用户态不可达 |

**SPTM/PPL 专用 `amfi` 解引用（在 RAPHAEL 均不编译，仅列出以证明已排查）**：
- `osfmk/arm64/sptm/pmap/pmap.c:11557,11576,11582,11583`：`optional nos_arm_asm config_sptm`（`osfmk/conf/files.arm64:16`），`CONFIG_SPTM=0` 不编译。
- `osfmk/arm/pmap/pmap.c:12955,12964`（`pmap_check_trust_cache_runtime_for_uuid_internal`）、`:13075`（`pmap_load_trust_cache_with_type_internal`）、`:13159`（`pmap_query_trust_cache_safe`）：均在外层 `#if PMAP_CS_PPL_MONITOR`（`pmap.c:12938`）内，RAPHAEL=0 不编译。
- `osfmk/arm/pmap/pmap.c:13546-13701`（`CoreEntitlements.ContextQuery`/`der_vm_*`/`Validate`/`AcquireUnmanagedContext` 等）和 `:14045`（`CoreEntitlements = &amfi->CoreEntitlements`，`pmap_accelerate_entitlements_internal` 与 provisioning profile 处理）：均在外层 `#if PMAP_CS_INCLUDE_CODE_SIGNING`（`pmap.c:13489`）内。RAPHAEL `PMAP_CS` 未定义（`NO_MONITOR`/`XNU_MONITOR` 无，`pmap_cs.h:64-67` 只有 `PMAP_CS` 定义才置 1），故 `PMAP_CS_INCLUDE_CODE_SIGNING` 为 0，**整段不编译**。这也是 `core/0001` 给 `pmap.c:12183` 加 `#if PMAP_CS_PPL_MONITOR || PMAP_CS_INCLUDE_CODE_SIGNING` 保护的原因（见 `core/0001` 补丁 `:518-527`）。

### 2.2 `libkern/os/log.c`、coprocessor、`libkern/coretrust`、`libkern/image4` 核查

- `libkern/os/`、`libkern/firehose/`、`bsd/kern/subr_log*.c`：grep `amfi`、`img4`、`trust_cache` 零命中。OSLOG 子系统（`STARTUP_SUB_OSLOG=12`）初始化不读 `img4if`/`amfi`（当前主线卡在 `oslog_init_firehose` 是独立问题，与本接口无关）。
- `libkern/coretrust/coretrust.c`（编入，`libkern/conf/files:105`）：只定义 `SECURITY_READ_ONLY_LATE(const coretrust_t *) coretrust = NULL` 与 `coretrust_interface_register()`（重复注册 panic），**无 CoreTrust 实现**。`coretrust` 全树解引用只有 `kern_codesigning.c:590`（`if (coretrust == NULL)` 安全分支，且外层 `csm_initialize_provisioning_profiles` 只在 `CODE_SIGNING_MONITOR=1` 的 `startup.c:761-764` 调用，RAPHAEL 跳过）和 `pmap.c:13681`（`PMAP_CS_INCLUDE_CODE_SIGNING=0` 不编译）。所以 `coretrust == NULL` 在本 M1/M2 前段路径安全。
- `libkern/image4/dlxk.c`（编入，`libkern/conf/files:110`）：只定义 `_dlxk` 注册槽与 `image4_dlxk_get(v)`（`:19` `if (v > _dlxk->dlxk_version)` 未判 NULL，需调用者保证已注册），同样只是注册壳，**不含 img4 解码或密码学实现**。
- coprocessor（`osfmk/kern/exclaves*`、`iokit` coprocessor 相关）：grep 无 `amfi`/`img4if` 解引用，且 `CONFIG_EXCLAVES=False`。

### 2.3 `trust_cache_runtime_init()` 逐行精确行为（`kern_trustcache.c:457-498`）

RAPHAEL 三个关键参数：
- `allow_second_static_cache = true`（`:464-466`，因 `CONFIG_SECOND_STATIC_TRUST_CACHE` 在 `MASTER.arm64.raphael` `SECURITY_BASE` 的 `second_static_trust_cache` 开启）。
- `allow_engineering_caches = false`（`:461` 默认，`#if TRUST_CACHE_INCLUDE_INTERNAL_CODE` `:468` 在 RELEASE 不成立，`trust_caches.h:32-34`）。
- `allow_legacy_caches = false`（`:462` 默认，`#ifdef XNU_PLATFORM_BridgeOS` `:472` 不成立）。

逐行步骤：

1. `:477-479` 检查 `img4if == NULL`：读 `img4if` 指针，NULL 则 `:478` `panic("image4 interface not available")`。
2. `:482-486` 检查 `amfi == NULL`（`:483` `panic("amfi interface not available")`）及 `amfi->TrustCache.version < 2`（`:485` `panic("amfi interface is stale: %u", amfi->TrustCache.version)`）：只读 `amfi` 指针与 `TrustCache.version` 字段，**不解引用任何函数指针**。
3. `:488-495` 调用 `trustCacheInitializeRuntime(trust_cache_rt, trust_cache_mut_rt, allow_second_static_cache, allow_engineering_caches, allow_legacy_caches, IMG4_RUNTIME_DEFAULT)`：
   - 求值实参 `trust_cache_rt`：全局指针本身（`:451` 初始化 `&trust_cache_rt_storage`，非 NULL），读在 `__DATA_CONST` 的指针变量。
   - 求值 `IMG4_RUNTIME_DEFAULT`：`runtime.h:995` `(img4if->i4if_v7.runtime_default)` —— **解引用 `img4if` 读取 `i4if_v7.runtime_default` 字段**（要求 `img4if` 指向有效映射的结构体内存）。
   - 进入 restored `EXTERNAL_HEADERS/TrustCache/API.h:28-50`（`static inline`）：
     - `memset(runtime, 0, sizeof(*runtime))`（`:37`）与 `memset(mutableRT, 0, sizeof(*mutableRT))`（`:38`）：清零 `trust_cache_rt_storage`（`__DATA_CONST`，此时可写）与 `trust_cache_mut_rt_storage`（可写 `__DATA`）。`memset` 为编译器内建/内核 libkern 符号，不依赖外部 `libTrustCache`。
     - `runtime->mutableRT = mutableRT`（`:41`）；`runtime->allowSecondStaticTC`（`:44`）、`allowEngineeringTC`（`:45`）、`allowLegacyTC`（`:46`）赋值。
     - `runtime->image4RT = image4RT`（`:49`）：把上一步读到的 `runtime_default` 指针原样存入。**不调用 `image4RT` 的任何方法，也不访问其指向的内存**（`Types.h:300-317` `TrustCacheRuntime_t` 布局：`image4RT`、三个 bool、`staticTCHead`、`engineeringTCHead`、`mutableRT`）。
   - 全函数 **0 次 `img4if`/`amfi` 回调调用**，只通过 `amfi->TrustCache` 读了 `version`。
4. `:497` `lck_rw_init(&trust_cache_rt_lock, &trust_cache_lck_grp, 0)`：纯内存初始化 `decl_lck_rw_data` 锁（`kern_trustcache.c:446-447`），不读 ADT、不碰接口回调。
5. 返回 `startup.c` 进入 `:772` `load_static_trust_cache()`。

### 2.4 `load_static_trust_cache()` 完整分支与返回路径（`kern_trustcache.c:1023-1159`）

| 顺序 | 行号与条件 | 行为（是否 panic、是否调 `amfi`/`img4if` 回调） |
| --- | --- | --- |
| 1 | `:1033` `trust_cache_static_init = true` | 写 `SECURITY_READ_ONLY_LATE(bool)` 标志（必须在 `machine_lockdown` 前） |
| 2 | `:1036` `if (trust_cache_rt == NULL)` | `:1037` return（本分支 `trust_cache_rt` 恒非 NULL，不进入） |
| 3 | `:1040` `if (amfi->TrustCache.version < 1)` | 读 `version` 字段；`< 1` 时 `:1042` 打印并 `:1043` return，不 panic 不调回调（我们 `version=3` 跳过） |
| 4 | `:1046` `SecureDTLookupEntry(NULL, "chosen/memory-map", &memory_map)` | `:1047` `err != kSuccess`（`kSuccess = 1`，`pexpert/device_tree.h:129`）→ `:1048` 打印 `unable to find chosen/memory-map...` → **`:1049` return，不 panic 不调任何回调**（本仓 `boot/adt/adtlib.py` 与 `boot/integrate.py` 均不创建 `/chosen/memory-map` 节点） |
| 5 | `:1052` `SecureDTGetProperty(memory_map, "TrustCache", ...)` | 若属性不存在（`err != kSuccess`），`tc_offsets=NULL`、`tc_segment_length=0`，直接跳过 `if` 到第 7 步 |
| 6a | `:1053-1057` 属性存在但 `tc_dt_prop_length != sizeof(DTTrustCacheRange)` | `sizeof(DTTrustCacheRange)` = 16（`vm_offset_t paddr` + `size_t length`，`trust_caches.h:56-59`）：`:1055` **panic** `unexpected size for TrustCache property`（在调 `loadModule` 之前） |
| 6b | 属性存在则 `:1059-1060` `tc_offsets = phystokv(tc_range->paddr)`、`tc_segment_length = tc_range->length` | 纯地址换算赋值（`arm_vm_init.c:1309-1344` 早已映射过同一 `TrustCache` 段；若 `paddr` 超出映射在 `phystokv` 阶段另有风险，属 ADT 异常输入，非默认路径） |
| 7 | `:1064` `if (tc_segment_length == 0)` | 若 `tc_offsets != NULL && num_caches != 0` → `:1066` **panic** `trust cache segment is zero length...`；否则 `:1070` 打印 `no external trust caches found (segment length is zero)` → **`:1071` return，不 panic 不调 `loadModule`**。**无 `TrustCache` 属性即走这里** |
| 8 | `:1072` `else if (tc_offsets->num_caches == 0)` | 非零长度但 0 个 cache → `:1073` **panic** |
| 9 | `:1079-1087` 溢出与段长度边界检查 | 失败均 **panic**（不调回调） |
| 10 | `:1092-1156` 循环 `num_caches` 次 | `i==0` 固定 `kTCTypeStatic` 与 `&trust_cache_static0`（`:1110-1113`）；`i==1` 且 `allowSecondStaticTC` 为第二静态（`:1116-1119`）；其余 `kTCTypeEngineering` 若 `allowEngineeringTC == false` 则 `:1123-1125` 打印跳过（RAPHAEL RELEASE 恒跳过 engineering）。每个实际加载项调 `:1133 amfi->TrustCache.loadModule(...)`：**若 `kTCTypeStatic` 返回非 `kTCReturnSuccess` 则 `:1144` panic `failed to load static trust cache module: %u`**（`:1143`）；engineering 失败只打印 `continue`（`:1146`）。全成功置 `trust_cache_static_loaded = true`（`:1155`） |

**对推荐方案的意义**：RAPHAEL 默认 ADT 下 `load_static_trust_cache` 在第 4 步（或第 7 步）安全返回，**连 `loadModule` 都不调用**；而 `loadModule` 本身我们也用真实模块解析/链表挂载实现（`REAL_LOAD`），所以即便后续测试卡注入合法 v1 静态 trust cache 段，也能真实加载、真实查询，失败则如实 panic 暴露输入/格式错误，绝不吞错假成功。

### 2.5 `trust_cache_rt` / `trust_cache_mut_rt` 与 `cs`/`proc`/vnode/`bsd_init` 调用入口核查

- **`cs_init`（`bsd/kern/kern_cs.c:163-189`，`STARTUP(CODESIGNING, STARTUP_RANK_FIRST, cs_init)` 在 `:190`）**：实际在 `startup.c:453` 的 `upto(OSLOG)` 内运行（不在 `bsd_init` 内）。函数体只调 `PE_parse_boot_argn`（且 `#if !SECURE_KERNEL` 门控——注意 `MASTER.arm64.raphael` 无 `secure_kernel` 选项，`SECURE_KERNEL=0`），**不查 trust cache、不碰 `amfi`**。
- **`code_signing_init`（`startup.c:534`）**：RAPHAEL `CODE_SIGNING_MONITOR=0` → 链接 `bsd/kern/code_signing/xnu.c:56-60` 的实现，仅 `lck_mtx_init(&compilation_service_lock, ...)`，**不查 trust cache、不碰 `amfi`**（`txm.c` 的 `code_signing_init` 在 `CODE_SIGNING_MONITOR` 非 TXM 时不链接——三个 `txm.c/ppl.c/xnu.c` 均为 `standard` 编译但内部按宏条件编不同符号定义）。
- **`code_signing_configuration(NULL, &cs_config)`（`startup.c:535` → `kern_codesigning.c:124-414`）**：纯配置位拼装与 boot-arg 解析（RELEASE 下 `:220-` 的 DEVELOPMENT/DEBUG `amfi` mask 解析段被 `#if DEVELOPMENT || DEBUG` 裁掉）。`#if CODE_SIGNING_MONITOR`（`:153`）整块跳过，`monitor_type` 保持 `CS_MONITOR_TYPE_NONE`（`:131` 局部初始化），`cs_monitor` 全局初值也是 `CS_MONITOR_TYPE_NONE`（`:111`），最后 `:393` `os_atomic_store(&cs_monitor, monitor_type, relaxed)`、`:403` release 存 `cs_config_set`。**不查 trust cache、不碰 `amfi`/`img4if`**。`cs_config` 结果不会关闭任何 XNU 锁，也不启动 AMFI。
- **`OSKextRemoveKextBootstrap`（`startup.c:783`）**：`libkern/OSKextLib.cpp:434-437` → `OSKext::removeKextBootstrap()`（`libkern/c++/OSKext.cpp:1156`）。grep `OSKext.cpp`/`OSKextLib.cpp` 无 `amfi`/`trust_cache` 查询；只清理 `__KLD`/PRELINK 段映射与 kext bootstrap 数据结构，不查信任缓存。
- **`pmap_lookup_in_static_trust_cache`（`pmap.c:14284`）与 `pmap_lookup_in_loaded_trust_caches`（`:14232`）**：
  - 在 RAPHAEL（`XNU_MONITOR=0`）下，`PMAP_SUPPORT_PROTOTYPES` 只声明 `extern ..._internal`（`osfmk/arm/pmap/pmap_internal.h:111-113`），`pmap.c:1402-1403` 的 `ppl_handler_table` 槽位在 `#if XNU_MONITOR`（`pmap.c:1351`）内不编译；`pmap_lookup_in_*` 非 PPL 包装函数（`:14232,14284`）直接调 `*_internal`，内部走 `#else` 分支调 `query_trust_cache(kTCQueryTypeLoadable / kTCQueryTypeStatic, ...)`（`pmap.c:14220,14266`）→ `xnu_query_trust_cache` → `amfi->TrustCache.query`（`kern_trustcache.c:636`），仅当返回 `KERN_SUCCESS` 才继续调 `queryGetFlags`/`queryGetHashType`（`pmap.c:14272-14273`）。
  - **树内 C 调用者**：grep 全 pinned 树除定义和 `pmap.h:847-848` 声明外无其他 `.c` 调用者（它们是导出的 kext/monitor KPI）。`query_trust_cache` 在树内唯一的 `.c` 调用者是 `bsd/vm/vm_unix.c:1294`（`shared_region_map_and_slide_setup` 中 shared cache 文件 cdhash 检查，`XNU_TARGET_OS_OSX && __arm64__` 下启用），只有映射用户态 dyld shared cache 才触发——在 `bsd_init` 完成、`net_init_run` 之后很久（且若无文件挂载/vnode open 根本不会执行）。
- **`bsd_init` → `net_init_run()`（`bsd/kern/bsd_init.c`）**：PRE-11 阶段表已列出全部 49 个活跃阶段（`throttle_init` → `kauth_init` → `mac_policy_initbsd` → … → `vfsinit`/`raphael_hfs_register` → `IOKitInitializeTime` → `mbinit`/`socketinit`/`domaininit` → `bsd_autoconf` → `net_init_run()` at `:874`）。逐点核对：**没有任何一步调用 `query_trust_cache`、`load_trust_cache`、`check_trust_cache_runtime_for_uuid` 或 `csops`**；`cs_init`/`code_signing_init` 在更早的 `kernel_bootstrap` 阶段已完成；vnode 挂载根文件系统在 `core/0003` 中被推迟到 `net_init_run` 与 `raphael_kernel_usb_start()` **之后**（`core/0003` 替换 `inittodr` 附近调用），且 `vfs_mountroot` 挂载 HFS 数据块本身不做代码签名验证（代码签名页验证只在可执行 `mmap`/pagein 时发生）。

### 2.6 `CONFIG_MACF` 与缺失 AMFI kext 对 M1 的影响

- `CONFIG_MACF=1`（`core/0001` `MASTER.arm64.raphael` `SECURITY_BASE` 含 `config_macf`）只编译 `security/mac_*.c` 框架本体，**不会自动编入任何 AMFI/Sandbox MAC 策略**。
- pinned 全树 `mac_policy_register` 调用点排查：
  - `security/mac_base.c:607` 是函数定义；`security/mac_policy.h:6459` 是 `MAC_POLICY_REGISTER` 声明宏（展开在 kext 自己的 init 函数里，XNU 内核 proper 无策略模块展开它）。
  - `bsd/kern/policy_check.c:555` `"CHECK"` 策略只在 `check_policy_init(flags)` 非零 flags 时注册，而唯一调用点 `bsd/kern/bsd_init.c:587` 在 `__i386__ || __x86_64__`（`:580`）内——**RAPHAEL arm64 不编译**。
  - `bsd/kern/kern_guarded.c:1601` `vng_policy_conf` 只在 `vnguard_policy_init` 内，由 `startup.c:741` 在 `CONFIG_VNGUARD` 下调用；RAPHAEL `CONFIG_VNGUARD=False`（`config_vnguard` 只在 `BSD_DEV`/`BSD_DEBUG`）→ **不执行**。
  - `mac_policy_initmach`（`security/mac_base.c:365-378`）只在 `load_security_extensions_function` 非空时调用它（该指针初值 0，`:359`；`libsa/bootstrap.cpp:162` 设置它，加载的是预链 kext collection 中的 MAC 策略扩展——RAPHAEL 无 KDK 强载、无预链 AMFI/Sandbox kext），然后置 `mac_late = 1`。故 `startup.c:738` 安全返回。
  - `mac_policy_initbsd`（`mac_base.c:384-409`）在 `bsd_init.c:578` 被调：只遍历已注册策略（`numloaded=0`、`maxindex=0`，`mac_base.c:338`；`entries` 零初始化使 `mac_get_mpc(0)` 为 NULL 跳过），打印 `"MAC Framework successfully initialized"` 后返回。
- **后果（必须向主线如实交代）**：
  - M1 到 `net_init_run` **完全不需要** AMFI kext 或任何 MAC 策略，框架空转安全通过。
  - 但因无 AMFI MAC 策略实现 `mpo_proc_check_run_cs_invalid` 等钩子，`mac_proc_check_run_cs_invalid` 等返回 0，`cs_allow_invalid`（`kern_cs.c:200-213`）不会被 MAC 拦截。我们 `amfi` 接口里的 `OSEntitlements` 保守拒绝回调只能保证**直接经 `amfi->OSEntitlements.*` 的查询 fail-closed**，不能替代 AMFI kext 在 `execve`/vnode 页签名验证/MAC 策略层的整体代码签名强制。
  - 结论：本方案解决的是 **M1 启动到 USB/UDP 日志**的接口根因；iOS 用户态（`launchd`、平台二进制）的代码签名/entitlement 强制属于后续 M2 单独立项（需真实 AMFI 等价 MAC 策略与密码学验证链，或明确的安全策略演进评审），绝不能用本方案宣称已具备 iOS AMFI 安全强度。

---

## 3. 候选正式根因方案对比与推荐

### 3.1 方案 A：XNU 内建最小但真实的 TrustCache 运行时接口（**推荐**）

- **形态**：经 `tools/xnu-tree` 导出独立末尾 `core/` 补丁（当前 `main` 直接加 1 个提交时编号为 `core/0010`，若 `core/0010` 已被先合入则为 `core/0011`），在 `libkern/amfi/` 新增一个 C 编译单元实现 `TrustCacheInterface_t` 全部 15 个回调与所需 `img4_interface_t`/`OSEntitlementsInterface_t` 保守回调，并通过 `STARTUP` 在 `__DATA_CONST` 只读前调用原生 `img4_interface_register()` / `amfi_interface_register()`。
- **不删 panic、不改 `kern_trustcache.c`**：Apple 原生的三道检查（`:477-486`）原样保留。如果我们的注册没运行，原生 `image4 interface not available` panic 照样触发——**不掩盖任何检查失败**。
- **真实语义（不挂空桩的依据）**：
  - `loadModule` 解析并校验真实模块头/长度/版本（v0/v1/v2，`RawTypes.h:18-100`），检查重复 UUID（真实返回 `kTCReturnDuplicate`），按 `type` 与 `allowLegacyTC` 检查合法性后挂入 `TrustCacheRuntime_t` 的真实链表（`Types.h:309-316`：`staticTCHead`/`engineeringTCHead` 或 `mutableRT->loadableTCHead`）。
  - `query` 在链表中按 `queryType` 过滤做真实 CDHash 查找（v1/v2 有序表二分查找，v0 无序表线性扫描；`kTCEntryHashSize` = `CS_CDHASH_LEN` = 20 字节），命中才返回 `buildTCRet(kTCComponentQuery, kTCReturnSuccess, 0)` 并填真实 `TrustCacheQueryToken_t{trustCache, trustCacheEntry}`；未命中返回 `kTCReturnNotFound`（`0x24`），上层 `xnu_query_trust_cache` 映射为 `KERN_NOT_FOUND`（`kern_trustcache.c:647-648`）。
  - `queryGet*`/`getCapabilities`/`getUUID`/`getModule`/`checkRuntimeForUUID` 全部从真实 `TrustCache_t` 与模块字节中读取对应字段/UUID/capabilities 位（v0=`kTCCapabilityNone`、v1=`HashType|Flags`、v2 再加 `ConstraintsCategory`，`Types.h:255-268`）。
  - **不可伪造的部分明确安全失败**：`load`（必须验证 image4 payload+manifest 签名，`API.h:88-92`）在本内建运行时中**没有 AppleImage4 密码学/证书链/nonce 验证引擎**，因此一律返回 `buildTCRet(kTCComponentLoad, kTCReturnUnsupported, 0)`（`kTCReturnUnsupported = 0x21`，`Return.h:59`），绝不把任意 payload 装入信任缓存。上层 `xnu_load_trust_cache` 对非 success/非 duplicate 返回 `KERN_FAILURE`（`:548-552`）；`load_trust_cache_with_type` 对需要 entitlement 的类型还会先经我们 fail-closed 的 `queryEntitlementStringWithProc` 返回 `KERN_DENIED`（`:843`）。`extractModule` 在未实现完整 DER 提取器前同样返回 `kTCReturnUnsupported`（`:buildTCRet(kTCComponentExtractModule, kTCReturnUnsupported, 0)`），绝不声称提取成功。
- **并发与段生命周期一致性**：
  - `trust_cache_runtime_init` 会在 `__DATA_CONST` 中初始化 `trust_cache_rt_storage`（`staticTCHead`/`engineeringTCHead` 初始为 0），静态 TC 在 `machine_lockdown` 前装入 `staticTCHead`/`engineeringTCHead`，与 Apple 设计一致（`Types.h:278-297` 注释）。
  - 动态 loadable TC 链表头放在 `runtime->mutableRT->loadableTCHead`（指向 `trust_cache_mut_rt_storage`，普通可写 `__DATA`），所以 `machine_lockdown` 后若未来真有合法途径增删动态 TC，链表头写入不会触发 `__DATA_CONST` 保护 fault。
  - 查询由调用方持 `trust_cache_rt_lock` 共享锁（`kern_trustcache.c:634`）、加载由 `xnu_load_trust_cache` 持独占锁（`:532`）或早期单线程调用，符合 `API.h:16-18` “库本身不加锁、调用方负责并发”契约。
  - 接口结构体 `raphael_img4_interface`、`raphael_amfi_interface` 及内部静态 `img4_runtime_t` 全部声明为 **`static const`**（普通 `const` 或 `SECURITY_READ_ONLY_LATE`，绝不标 `__startup_const`/`__startup_func`），链接后位于 `__DATA_CONST`/`__TEXT` 持久只读区，`machine_lockdown` 后仍然有效，且不会被写坏。

### 3.2 方案 B：直接编官方 AMFI/img4 源码或外部模块 `link/0001` 接入（**主体不可行；外部模块方式可作备选但劣于 A**）

**B1 — “直接编官方 AppleMobileFileIntegrity / AppleImage4 / libTrustCache” 被闭源事实排除**：

- pinned XNU 树内 `libkern/amfi/` 只有 `amfi.c`（14 行注册壳），`libkern/img4/` 只有 `interface.c`（18 行注册壳）。`find` 全 pinned 树没有任何 `AppleMobileFileIntegrity`、`AppleImage4`、`AMFI` 主体或 `libTrustCache` 源文件；`libkern/coretrust/coretrust.c` 与 `libkern/image4/dlxk.c` 也只是 NULL 注册槽（§2.2）。
- 头文件只给 `extern` 声明：`TrustCache/API.h` 声明 `trustCacheLoad`/`trustCacheQuery` 等，但无实现；`CoreEntitlements/Errors.h` 的 `kCENoError` 是 `extern CEError_t`，其实体与 `CEValidate`/`der_vm_*` 都在闭源 CoreTrust/AMFI kext 中；`EXTERNAL_HEADERS/img4/*.h` 中的函数在 `XNU_KERNEL_PRIVATE` 下全部重定向到 `img4if->` 间接调用（AppleImage4 kext 内才实现）。
- Apple 官方信任缓存接口设计本来就是“AMFI kext + AppleImage4 kext 在 kext 内链接闭源 libTrustCache/AppleImage4 库后，通过 `*_interface_register` 把函数指针表交给 XNU proper”（`interface.h:30-32` 注释 `Interfaces to register the AppleImage4 interface with xnu-proper to avoid a build-time layering inversion`）。RAPHAEL `core/0001` 明确 `nos_arm_asm` + `nos_arm_pmap`、无 KDK 强载（`link_kdk.patch` 白名单不含 RAPHAEL），没有也不允许来源不明地塞入预编译 Apple AMFI kext 二进制（`AGENTS.md` 规则 9 禁来源不明预编译二进制，规则 10 禁旧仓代码）。
- 因此**“把官方 AMFI kext 编进来”这条路在公开 pin 树中不存在源码闭包**，排除幻想。

**B2 — 通过本仓外部模块机制（`drivers/` + `link/0001`）提供自研最小接口**：

- 机制核实：
  - `kernel/module_contract.py` 发现 `drivers/**/module.json`（`MODULE_REQUIRED_FIELDS` 含 `sources`/`include_dirs`/`exports`/`link_check` 等），`boards/raphael/modules.toml` 的 `daily`/`debug`/`recovery` 列表选择启用模块。
  - `kernel/ci_modules.py`（`:21-41` `KERNEL_CFLAGS`）在 macOS runner 用 `xcrun --sdk macosx clang -arch arm64e -mkernel -mcpu=cortex-a76 -fno-ptrauth-*` 编译成 `.o`，**头文件只加 macOS SDK `Kernel.framework` 的 `PrivateHeaders`/`Headers`**（`_kernel_header_flags`，`:66-81`），**不加 XNU 源码树 `libkern/` 与 `EXTERNAL_HEADERS` 的 `-I`**。
  - `link/0001` 补丁修改 `makedefs/MakeInc.kernel`，把 `$(EXTERNAL_MODULE_OBJECTS)` 追加到 `link.filelist` / `nonltolink.filelist`，与内核其它 `.o` 一起交 `$(LD)` 链接——所以外部 `.o` **在链接期可以解析非 static 的内核内部符号**（包括 `img4_interface_register`/`amfi_interface_register`），也可以通过 `STARTUP` 宏或 `core/0001` 已有的 `raphael_kernel_bringup(args)` 调用点（`arm_init` 内，`machine_startup` 之前）触发注册（全局 `img4if`/`amfi` 变量在 `machine_lockdown` 前均可写）。
- 外部模块方式的具体障碍与劣势：
  1. 头文件与宏环境不匹配：外部编译用 SDK Kernel.framework 头（版本未必精确等于 pinned `xnu-11215.81.4` 的 `img4_interface_t` v20 字段布局），且不定义 `XNU_KERNEL_PRIVATE`（`ci_modules.py` `KERNEL_CFLAGS` 只有 `-DKERNEL`），导致 `IMG4_RUNTIME_DEFAULT` 展开为 `(&_img4_runtime_default)`（`runtime.h:993` 的外部符号 `_img4_runtime_default`，在 `kernel.macho` 中**不存在定义**，静态链接将报 undefined symbol！）；`TrustCache/API.h` 在 SDK `PrivateHeaders/platform/TrustCache/` 下，新版 `trustCacheLoadModule` 标记了 `__attribute__((unavailable("replaced with: trustCacheLoadModuleRange")))`（本机 KDK 对照证实），直接调用会编译报错。
  2. 即便绕过这些（自写布局重复声明结构体），也违背 `AGENTS.md` 单一事实来源/禁止复制常量布局的精神，且需要改 `modules.toml` 三个 profile（影响 `kernel/manifest.py` 模块清单、日/调试构建对象计数与相关测试）。
  3. `module_contract.py` 是驱动模块契约（强调驱动模块间接口与 `exports`/`link_check` marker），把内核全局安全接口实现塞进 driver 模块目录在分层上不如 `libkern` 内建清晰。
- 结论：方案 B 作为“外部模块独立实现”技术上能链接，但头文件/宏摩擦大、要改 `modules.toml` 且职责错位，**不如方案 A 直接放进 XNU `libkern` 原生编译单元**。

### 3.3 方案 C：配置宏层调整（`CONFIG_SPTM`/`PMAP_CS_PPL_MONITOR` 等）——**不可行，明确排除**

- **`CONFIG_SPTM`（SPTM 分支，`kern_trustcache.c:50-272`）**：
  - 该分支虽然 `trust_cache_runtime_init` 仍检查 `img4if`/`amfi`（`:98-107`）→ 即使开了 SPTM 也照样因 `img4if==NULL` panic，**根本绕不过本问题**。
  - 且后续 `get_trust_cache_info()`（`:73-92`）与 `txm_load_trust_cache` 等都调 `txm_kernel_call(&txm_call)`（trusted execution monitor hypervisor/monitor 调用）与 `txm_transfer_region`（TXM 内存重定型），依赖 Apple SPTM/TXM 硬件与 `TrustCache` 由 TXM 托管。SM8150（高通平台）没有 Apple SPTM/TXM，`MASTER.arm64.raphael` 也没有启用 SPTM（`MakeInc.def` `SPTM_ENABLED_SOCS_MacOSX = t8132`）。
- **`PMAP_CS_PPL_MONITOR`（PPL 分支，`:274-436`）**：
  - `pmap_cs.h:69-75`：`CONFIG_SPTM=0` 时 `PMAP_CS_PPL_MONITOR` 等于 `XNU_MONITOR`；打开它需要 `XNU_MONITOR`（Apple PPL 监控器）。
  - 该分支 `trust_cache_runtime_init` 同样在 `:306-315` 检查 `img4if`/`amfi`/`version >= 2`（panic 不消失），随后 `trustCacheInitializeRuntime` 写 `ppl_trust_cache_rt`（PPL 专属段 `ppl.c`/`pmap_data`），查询/加载必须 trap 进 PPL（`pmap_query_trust_cache`/`pmap_load_trust_cache_with_type`）。
  - RAPHAEL `NO_MONITOR` 是板级硬事实（无 Apple PPL 固件与 APRR 保护状态切换，SM8150 也无 Apple PPL）；开启 `XNU_MONITOR` 会触发 `core/0001` 移除 AMCC/KTRR 源、缺少 PPL trap 入口等一系列不可解依赖，且违反 PRE-11 模型 `FORBIDDEN_RAPHAEL_MACROS` 约束。
- **其它宏（`CONFIG_SECOND_STATIC_TRUST_CACHE`、`TRUST_CACHE_INCLUDE_INTERNAL_CODE`、`XNU_HAS_LEGACY_TRUST_CACHE_LOADING`）**：只改变已注册接口后的策略开关，**不改变 `img4if == NULL` 即 panic 的事实**，任何组合都不能单独消除 panic；靠删 panic 或 `#if 0` 跳过属于“绕过 panic 的症状掩盖”，任务卡与 AGENTS 规则 8（不放宽检查/安全策略）明确禁止。

### 3.4 方案 A 推荐细节：注册时机、常量与全字段语义表

#### 3.4.1 精确施工参数

- **注册入口宏**：`STARTUP(CODESIGNING, STARTUP_RANK_SECOND, raphael_trust_if_register_startup)`
  - `STARTUP_SUB_CODESIGNING` = 11（`osfmk/kern/startup.h:73`）；`STARTUP_RANK_SECOND` = 1（`startup.h:129` 起，FIRST=0、SECOND=1）。
  - 回调原型：`static void __startup_func raphael_trust_if_register_startup(void)`（与 `cs_init` `kern_cs.c:161-190` 完全同款写法；`__STARTUP` 宏在 `startup.h:748-757` 生成 `__BOOTDATA,__init_entry_set` 描述符，函数体必须在只读锁紧前运行完）。
  - 执行点：`kernel_startup_initialize_upto(STARTUP_SUB_OSLOG)`（`osfmk/kern/startup.c:453`），排在 `cs_init`（rank FIRST，同函数体不读 `img4if`/`amfi`）之后、所有 OSLOG 回调之前。时序满足 `register_stage < trust_cache_runtime_init_stage < machine_lockdown_ro_stage`（`startup.c:453` < `startup.c:769` < `arm_vm_init.c:1750`/`startup.c:794`）。
  - 回调体内：仅构造/引用编译期 `static const` 结构体，顺序调 `img4_interface_register(&raphael_img4_interface);` 与 `amfi_interface_register(&raphael_amfi_interface);`（先 img4 后 amfi，使任何可能观察中间态的代码都先看到 img4；单线程早期启动无并发读者）。若 `img4if` 或 `amfi` 已被第三方注册，原生 `register` 内部的 panic 会原样暴露冲突。
- **关键初始化常量**：
  - `img4_interface_t`：`.i4if_version = IMG4_INTERFACE_VERSION`（`20u`）。
  - `amfi_t`：`.TrustCache = { .version = TRUST_CACHE_INTERFACE_VERSION, ... }`（`3u`，满足 `>=2`/`>=1`/`>=3` 全部门槛；`amfi_t` 无顶层 `.version` 字段）。
  - `OSEntitlements`：`.version = OSENTITLEMENTS_INTERFACE_VERSION`（`1u`）。
  - 内部静态 `img4_runtime_t raphael_img4_runtime`（`img4if->i4if_v7.runtime_default` 和 `runtime_pmap_cs` 都指向它，或分别两个同名/不同名 `const` 实例）：`.i4rt_version = IMG4_RUNTIME_STRUCT_VERSION`（`5u`，`runtime.h:868`）、`.i4rt_name = "raphael-builtin-no-image4-verify"`（非 NULL 字符串字面量，满足 `runtime.h` 字段契约）、分配器回调若实现需真实（见下），验签/nonce 相关回调全部 `SAFE_FAIL_UNSUPPORTED`。
- **防误开宏保护**：在 `raphael_trust_runtime.c` 中加编译期断言式检查：
  `#if CONFIG_SPTM || PMAP_CS_PPL_MONITOR || PMAP_CS_INCLUDE_CODE_SIGNING` → `#error "raphael builtin trust runtime requires non-monitor non-PMAP_CS config"`，防止未来有人在未实现 `CoreEntitlements` 与 PPL 接口的前提下误开这些宏而链接出会在运行期解引用 NULL `CoreEntitlements` 函数指针的内核。

#### 3.4.2 `img4_interface_t` 全字段清单与语义分类（共 `1 + 10 + 20 个子结构全部字段`）

语义分类标记：**`PTR_FAIL_NULL`**（返回指针型回调返回 `NULL`，调用方均已检查 NULL）、**`ERR_FAIL_ENOTSUP`**（返回 `errno_t` 回调返回 `ENOTSUP=45`，`errno.h:146`）、**`VOID_SAFE`**（无返回值的清理/不生效操作，不产生假对象）/ **`RETIRED_NULL`**（`img4_retired_t` 退役占位槽填 `NULL`）/ **`DATA_CONST`**（真实数据指针字段）。所有函数型回调均显式赋值非 NULL 的 C 函数（除 `RETIRED_NULL` 与纯数据指针槽外），保证意外调用也走安全失败返回而不是 NULL 函数指针取指异常；`VOID_SAFE` 项在 XNU 内均无 M1 调用路径，且配套的非 void 验证/读取回调一律失败，不会把状态推入成功分支。

| 子结构（行号） | 字段（类型/函数签名要点） | 推荐值与语义类别 |
| --- | --- | --- |
| 顶层 `:223` | `i4if_version`（`const uint32_t`） | `IMG4_INTERFACE_VERSION`（20u），版本常量 |
| 顶层 `:224-233` | `i4if_init`, `i4if_set_nonce`, `i4if_get_trusted_payload`, `i4if_get_trusted_external_payload`, `i4if_destroy`, `i4if_payload_init`, `i4if_payload_destroy`, `i4if_environment_platform`, `i4if_environment_reserved`, `i4if_environment_trust_cache`（全为 `img4_retired_t` = `const void *`） | 全部 `NULL`（`RETIRED_NULL`，XNU 从不读取） |
| `i4if_v1` `:234-239` | `set_nonce_domain`（`img4_retired_t`）→ `NULL`；`nonce_domain_copy_nonce`（`(nd,n)->errno_t`）→ 返回 `ENOTSUP`；`nonce_domain_roll_nonce`（`(nd)->errno_t`）→ 返回 `ENOTSUP`；`nonce_domain_trust_cache`（`const img4_nonce_domain_t *`）→ `NULL` | 1 `RETIRED_NULL` + 2 `ERR_FAIL_ENOTSUP` + 1 `DATA_CONST(NULL)` |
| `i4if_v2` `:240-242` | `payload_init_with_vnode_4xnu`（retired） | `NULL`（`RETIRED_NULL`） |
| `i4if_v3` `:243-246` | `nonce_domain_pdi`, `nonce_domain_cryptex`（`const img4_nonce_domain_t *`） | 均 `NULL`（数据常量指针，不提供伪造 nonce 域） |
| `i4if_v4` `:247-249` | `environment_init_identity`（retired） | `NULL` |
| `i4if_v5` `:250-254` | `environment_t2`, `environment_init_from_identity`, `identity_init_from_environment`（retired） | 均 `NULL` |
| `i4if_v6` `:255-257` | `environment_x86`（retired） | `NULL` |
| `i4if_v7` `:258-289`（30 个字段） | 8 个 chip 常量指针：`chip_ap_sha1`, `chip_ap_sha2_384`, `chip_ap_hybrid`, `chip_ap_reduced`, `chip_ap_software_ff00`, `chip_ap_software_ff01`, `chip_x86`, `chip_x86_software_8012` → `NULL`；`chip_init_from_buff` `(buff,len)->img4_chip_t*` → 返回 `NULL`；`chip_select_personalized_ap`, `chip_select_effective_ap` → 返回 `NULL`；`chip_instantiate` `(chip,inst)->errno_t` → `ENOTSUP`；`chip_custom` `(inst,chip)->const img4_chip_t*` → `NULL`；`firmware_new`, `firmware_new_from_vnode_4xnu`, `firmware_init_from_buff` → 返回 `NULL`；`firmware_init`, `firmware_attach_manifest`, `firmware_execute`（3 个 legacy void）→ `VOID_SAFE` 空操作（不创建固件对象）；`firmware_destroy` `(img4_firmware_t *fw)` → `VOID_SAFE` 真实清理：若 `fw` 非空则 `*fw = NULL`；`image_get_bytes`, `image_get_property_bool`, `image_get_property_uint32`, `image_get_property_uint64`, `image_get_property_data` → 返回 `NULL`；`firmware_spec`, `chip_spec`（`const img4_object_spec_t *`）→ `NULL`；`runtime_default`（`const img4_runtime_t *`）→ **`&raphael_img4_runtime`**（非 NULL 真实 `const` 描述符，供 `trust_cache_rt->image4RT` 存储）；`runtime_pmap_cs`（`const img4_runtime_t *`）→ **`&raphael_img4_runtime`**（非 NULL，防 `xnu.c:202` `IMG4_RUNTIME_PMAP_CS->...` 二级指针解引用崩溃）；`buff_dealloc` `(img4_buff_t *buff)` → `VOID_SAFE`：若 `buff` 非空将其 `i4b_bytes=NULL, i4b_len=0`（本实现从不堆分配 `img4_buff` 字节，清零即真实释放其视图，无内存泄漏） | `runtime_default`/`runtime_pmap_cs` 为**必须可读的非 NULL 数据指针**；其余函数型回调全部显式安全失败或安全清理 |
| `i4if_v8` `:290-294` | `chip_ap_permissive`, `chip_ap_hybrid_medium`, `chip_ap_hybrid_relaxed` | 均 `NULL` |
| `i4if_v9` `:295-297` | `firmware_evaluate` `(fw,chip,nonce)->errno_t` | 返回 `ENOTSUP`（`ERR_FAIL_ENOTSUP`，替代 legacy void `firmware_execute` 的现代验证入口，失败明确） |
| `i4if_v10` `:298-300` | `firmware_select_chip` | 返回 `NULL`（`PTR_FAIL_NULL`） |
| `i4if_v11` `:301-320` | `chip_ap_datacenter_development`, `chip_ap_intransigent`, `chip_ap_category`, `chip_ap_ddi`, `chip_ap_developer_disk_image`, `chip_ap_software_ff06`, `chip_ap_supplemental`（7 chip 指针）与 `runtime_object_spec_supplemental_root`（`const img4_runtime_object_spec_t *`）→ `NULL`；`runtime_find_object_spec` → `NULL`；`runtime_execute_object` `(rt,spec,payload,manifest)->errno_t` → `ENOTSUP`；`runtime_copy_object` `(rt,spec,payload,len)->errno_t` → `ENOTSUP` | 对象规格返回 `NULL` 使 `image4_get_object_spec_from_index` 调用方先拿到 `ENOENT`（`xnu.c:258`）安全退出 |
| `i4if_v12` `:321-331`（9 个字段） | `nonce_domain_ddi`, `nonce_domain_ephemeral_cryptex` 2 个 nonce 数据指针与 6 个 category chip（`chip_ap_category_ff02`, `chip_ap_category_ff03`, `chip_ap_category_ff04_f0`, `chip_ap_category_ff04_f1`, `chip_ap_category_ff04_f2`, `chip_ap_category_ff04_f3`）数据指针共 8 个数据指针 → `NULL`；`chip_select_categorized_ap` 函数 → 返回 `NULL` | 全 `NULL` |
| `i4if_v13` `:332-336` | `chip_ap_vma2`, `chip_ap_vma2_clone`, `pmap_data_spec` | 均 `NULL` |
| `i4if_v14` `:337-339` | `nonce_domain_preroll_nonce` | 返回 `ENOTSUP` |
| `i4if_v15` `:340-343` | `get_manifest`（`img4_get_manifest_t`，`(buff,len,storage)->const img4_buff_t*`）、`get_payload`（`img4_get_payload_t`） | **均显式返回 `NULL`（`SAFE_FAIL_UNSUPPORTED`）**：未实现 DER 提取器前绝不伪造 payload/manifest 指针。`load_trust_cache_with_type` 检查到 `NULL` 会打印并返回 `KERN_NOT_FOUND`（`kern_trustcache.c:812-821`），属诚实失败（不伪签通过）。若后续选择实现纯 DER TLV 提取，也可升级为 `REAL_QUERY` 级字节提取，本卡不要求 |
| `i4if_v16` `:344-348` | `chip_select_personalized_sep`；`nonce_domain_cryptex1_boot`, `nonce_domain_cryptex1_asset` | 均 `NULL` |
| `i4if_v17` `:349-361` | `chip_select_cryptex1_boot`, `chip_select_cryptex1_preboot`（函数）；`chip_cryptex1_boot`, `chip_cryptex1_boot_reduced`, `chip_cryptex1_boot_x86`, `chip_cryptex1_boot_vma2`, `chip_cryptex1_preboot`, `chip_cryptex1_preboot_reduced`, `chip_cryptex1_preboot_x86`, `chip_cryptex1_preboot_vma2`, `chip_cryptex1_asset`（9 chip 数据指针） | 全返回/字段 `NULL` |
| `i4if_v18` `:362-377` | `nonce_domain_cryptex1_snuf_stub`, `chip_cryptex1_asset_x86`, `chip_cryptex1_boot_proposal`, `chip_cryptex1_boot_reduced_proposal`, `chip_cryptex1_boot_vma2_proposal`, `chip_cryptex1_boot_vma2_clone_proposal`（6 数据指针）→ `NULL`；`chip_get_cryptex1_boot`, `chip_get_cryptex1_boot_proposal`（函数）→ `NULL`；`image_get_entitlement_bool`, `uint32`, `uint64`, `data`（4 函数）→ `NULL`；`runtime_object_spec_local_policy`, `chip_ap_local_blessed`（2 数据指针）→ `NULL` | 全 `NULL` |
| `i4if_v19` `:378-384` | `nonce_domain_peek_nonce` → `ENOTSUP`；`chip_cryptex1_boot_relaxed_x86`, `chip_cryptex1_preboot_relaxed_x86`, `chip_cryptex1_boot_static_x86`, `chip_cryptex1_preboot_static_x86` → `NULL` | 混合如上 |
| `i4if_v20` `:385-390` | `nonce_domain_get_from_handle`；`chip_cryptex1_generic`, `chip_cryptex1_generic_supplemental`, `chip_cryptex1_generic_x86` | 全 `NULL` |

**`img4_runtime_t` 内部描述符 `raphael_img4_runtime`**（`runtime.h:950-971`）：
- `.i4rt_version = IMG4_RUNTIME_STRUCT_VERSION`（5u）、`.i4rt_name` 如上、`i4rt_init = NULL`（可选回调，注释明确可空 `NULL`）、`i4rt_alloc`/`i4rt_dealloc`/`i4rt_alloc_type`/`i4rt_dealloc_type` 若设则指向真实 `kalloc_data`/`kfree_data` 薄包装或保持 `NULL`（libTrustCache 本体不被调用，只有显式非空回调才安全）；`i4rt_copy_nonce` → `ENOTSUP`（使 `xnu_image4_copy_nonce` 返回非 0 真实失败）；`i4rt_execute_object`/`i4rt_copy_object` → `ENOTSUP`；`i4rt_set_nonce`/`i4rt_roll_nonce` 为 void 类型（`runtime.h:750,767`）填显式空操作（不存储任何 nonce——因此后续 `copy_nonce` 永远失败返回 `ENOTSUP`，fail-closed，绝不伪造已设置 nonce 成功）。

#### 3.4.3 `amfi_t` / `TrustCache` / `OSEntitlements` 全字段语义表

`amfi.TrustCache`（`TrustCacheInterface_t`）：

| 回调字段 | 语义类别 | 真实行为与返回码（`TCReturn_t` 经 `Return.h:108` `buildTCRet` 构造，字段字节布局 `component`(bits 0-7) / `error`(bits 8-15) / `uniqueError`(bits 16-31)） |
| --- | --- | --- |
| `.version` | 版本常量 | `TRUST_CACHE_INTERFACE_VERSION`（`3u`） |
| `loadModule` | **`REAL_LOAD`** | 校验参数非空（`dataAddr != 0`, `dataSize >= 24` 头长）、`type` 仅允许 `kTCTypeStatic`/`kTCTypeEngineering`/`kTCTypeLegacy`（且 Legacy 需 `runtime->allowLegacyTC`，否则 `kTCReturnNotPermitted=0x27`）、Engineering 需 `allowEngineeringTC` 或由调用方早期加载策略决定（建议尊重 `allowEngineeringTC`：false 时返回 `kTCReturnNotPermitted`）；校验 `version` 为 `0/1/2`（`kTCVersion0..2`），按版本定 entry 大小（v0=20，v1=`sizeof(TrustCacheEntry1_t)`=22，v2=`sizeof(TrustCacheEntry2_t)`=24），除法/乘法防溢出校验 `numEntries * entry_size + hdr_size <= dataSize`，UUID 重复检查（重复返回 `kTCReturnDuplicate=0x23`）。成功时填 `trustCache->{type, module=(const TrustCacheModuleBase_t *)dataAddr, moduleSize=dataSize}` 并挂入对应双向链表头（`staticTCHead`/`engineeringTCHead`/`mutableRT->loadableTCHead`），返回 `kTCReturnSuccess`（`0x00`）。**失败绝不挂链** |
| `load` | **`SAFE_FAIL_UNSUPPORTED`** | 需要真实 image4 验签，当前内核无 AppleImage4 验证器：返回 `buildTCRet(kTCComponentLoad, kTCReturnUnsupported, 1)`（`.error = kTCReturnUnsupported = 0x21`）。**绝不返回 `kTCReturnSuccess`、绝不挂链**。调用方 `xnu_load_trust_cache` 映射为 `KERN_FAILURE`（`5`）并自行释放临时分配（`:548-561`），故本回调绝不 free 借用指针 |
| `query` | **`REAL_QUERY`** | 校验 `runtime != NULL`、`CDHash != NULL`、`queryType < kTCQueryTypeTotal`（非法 `kTCReturnInvalidArguments=0x25`）。按 `queryType`（`kTCQueryTypeAll` 搜全部已挂链静态+工程+loadable；`kTCQueryTypeStatic` 搜 `staticTCHead`（Apple 语义含 engineering 时同步搜 `engineeringTCHead`）；`kTCQueryTypeLoadable` 搜 `mutableRT->loadableTCHead`）真实遍历已挂链模块查找 20 字节 `CDHash`。**命中**才返回 `.error = kTCReturnSuccess` 并在 `queryToken != NULL` 时写 `queryToken->trustCache = tc; queryToken->trustCacheEntry = entry_ptr;`（`queryToken` 允许为 NULL，因 `pmap_lookup_in_loaded_trust_caches_internal` 在 `pmap.c:14221` 传 NULL）；**未命中**返回 `.error = kTCReturnNotFound`（`0x24`），不改 `queryToken` |
| `getCapabilities` | **`REAL_QUERY`** | 校验 `trustCache && trustCache->module && capabilities`，按模块真实 `version` 写 `kTCCapabilityNone`(0) / `kTCCapabilityHashType|kTCCapabilityFlags`(3) / 再加 `kTCCapabilityConstraintsCategory`(4)（v2=7），返回 `kTCReturnSuccess`（读的是真实已存在对象属性，不是信任放行） |
| `queryGetTCType` | **`REAL_QUERY`** | 校验 token/`typeRet` 与 `queryToken->trustCache` 非空，写 `*typeRet = queryToken->trustCache->type`，返回 `kTCReturnSuccess` |
| `queryGetCapabilities` | **`REAL_QUERY`** | 调同一 `getCapabilities(queryToken->trustCache, capabilities)` 逻辑，返回真实 capabilities |
| `queryGetHashType` | **`REAL_QUERY`** | 校验 token 与模块支持 `HashType` capability（v0 不支持则返回 `kTCReturnUnsupported`）；从 `TrustCacheEntry1_t`/`2_t` 偏移 20 处读真实 `hashType` 写入 `*hashTypeRet`，返回 `kTCReturnSuccess` |
| `queryGetFlags` | **`REAL_QUERY`** | 同上，偏移 21 处读真实 `flags` 写入 `*flagsRet`（`uint64_t*`），v0 返回 `kTCReturnUnsupported` |
| `queryGetConstraintCategory` | **`REAL_QUERY`** | 仅 v2 模块支持，偏移 22 处读 `constraintCategory` 写入 `*constraintCategoryRet`；v0/v1 返回 `kTCReturnUnsupported`（`0x21`），绝不乱填 0 冒充支持 |
| `constructInvalid` | **`REAL_LOAD`** | 校验模块头/版本/长度合法后填 `trustCache` 字段且 `type = kTCTypeInvalid`（`0xFF`），**绝不挂入 `runtime` 链表**（因此 `query` 永远不会因它命中信任项，符合“invalid” 语义）。成功返回 `kTCReturnSuccess`（构造对象本身是真构造，非伪造签名有效） |
| `checkRuntimeForUUID` | **`REAL_QUERY`** | 遍历运行时三个真实链表头比对每个 `module` 偏移 4 处的 16 字节 UUID；找到才返回 `kTCReturnSuccess`（且 `trustCacheRet != NULL` 时写 `*trustCacheRet = tc`），未找到返回 `kTCReturnNotFound`（`xnu_check_trust_cache_runtime_for_uuid` 据此返回 `KERN_NOT_FOUND`，`:683-684`） |
| `extractModule` | **`SAFE_FAIL_UNSUPPORTED`** | 未接入完整 img4 DER 提取器前返回 `buildTCRet(kTCComponentExtractModule, kTCReturnUnsupported, 1)`，不填 `trustCache` 假模块 |
| `getModule` | **`REAL_QUERY`** | 校验 `trustCache`/`moduleAddrRet`/`moduleSizeRet` 非空，写真实 `trustCache->module` 地址与 `trustCache->moduleSize`，返回 `kTCReturnSuccess`（仅返回字节指针，不宣称签名有效） |
| `getUUID` | **`REAL_QUERY`** | 校验非空，`memcpy(returnUUID, (const uint8_t *)trustCache->module + 4, 16)` 真实 UUID，返回 `kTCReturnSuccess` |

`amfi` 顶层与 `OSEntitlements`（M1 全部不可达，但提供显式非 NULL 保守函数防止任何非内核调用触发 NULL 跳址或假授权）：

- `OSEntitlements.version = OSENTITLEMENTS_INTERFACE_VERSION`（`1u`）。
- `queryEntitlementBoolean` / `WithProc`：返回 `KERN_DENIED`（`53`）。调用方 `IOTaskHasEntitlement` 仅在 `ret == KERN_SUCCESS` 时返回 `true`（`IOKitBSDInit.cpp:1607`），故 `KERN_DENIED` → 布尔 entitlement **恒为 false**（安全拒绝）。
- `queryEntitlementString` / `WithProc`：返回 `KERN_DENIED` → `IOTaskHasStringEntitlement` 返回 `false`（`IOKitBSDInit.cpp:1577`）→ `load_trust_cache_with_type` 的 `"com.apple.private.pmap.load-trust-cache"` entitlement 检查返回 `KERN_DENIED`（fail-closed）。
- `copyEntitlementAsOSObject` / `WithProc`：先把 `*entitlement_object = NULL`（入参非空时）再返回 `KERN_NOT_FOUND`（`56`）→ `IOTaskGetEntitlement` 在 `:1641` 判 `ret != KERN_SUCCESS` 返回 `NULL`（注意它在 `:1644` 还有 `assert(entitlement_object != NULL)`，非零返回跳过 assert，`MACH_ASSERT=0` 时 assert 本身也为空宏）。
- `adjustContextWithMonitor` / `adjustContextWithoutMonitor`：返回 `KERN_DENIED` → `ubc_subr.c:4460-4468` 判非 `KERN_SUCCESS` 打印并 `return EPERM`（`1`）→ entitlement 上下文调整失败拒绝，绝不返回 `KERN_SUCCESS` 放行未验证 entitlement。
- 顶层：`OSEntitlements_invalidate` 为显式空操作（本运行时从不创建/分发 `OSEntitlements` 对象，因此真实对象的释放需求不存在）；`OSEntitlements_asdict` 返回 `NULL`；`OSEntitlements_query` 返回 `NULL`（`(CEError_t)0`——非真实 `kCENoError` 外部指针，调用方按非零错误处理）；`OSEntitlements_get_transmuted` / `get_xml` 返回 `false`（不写 `*blob`）；`get_legacy_profile_exemptions` / `get_udid` 返回 `false`（不提供伪造 profile 豁免或伪造 UDID）；`query_context_to_object` 返回 `NULL`。`CoreEntitlements` 保持零初始化（`{0}`），其唯一解引用域 `#if PMAP_CS_INCLUDE_CODE_SIGNING` 已被文件头 `#error` 禁止开启。

#### 3.4.4 为什么“安全失败返回”不属于“空桩伪造成功”——仓库规则原文对照

仓库硬规则原文（`AGENTS.md:62,90,91,100`）：

- `AGENTS.md:62`：`未实现或仅部分实现的子命令不要假称可用：tools/build kernel（本地内核预检）尚未实现；tools/build release 仅 --dry-run/--validate-manifest…；tools/device flash-boot/erase 未实现且调用明确非零拒绝`。→ 先例正是“**未实现的危险能力明确非零/错误拒绝**”。
- `AGENTS.md:90`（硬规则 6）：`测试必须能失败`。
- `AGENTS.md:91`（硬规则 7）：`无死代码、无补丁叠补丁…`（本方案新增独立功能补丁与单个新文件，不是对已合入补丁的叠床架屋修补）。
- `AGENTS.md:92`（硬规则 8）：`不放宽检查：不删/弱化校验、测试、断言、编译警告、安全策略`。→ 本方案**一行不删 `kern_trustcache.c` 的 panic 检查**，不放宽 `amfi`/`img4if` 校验。
- `docs/PRE-MORTEM.md:35`（A2 行）：`运行期调用缺失 Apple-only 导出…可能 panic，需随 M1/M2 真机失败逐项定位，不得用空桩静默成功`；`:61`（C1 行）：`不要以空桩隐藏权限失败`。`docs/post-pmap-startup-bootstrap-analysis.md:328`：后续最小适配也`不能以空桩静默成功（遵守仓库“不挂空桩”原则）`。
- `docs/tasks/M3/T-M3-PRE-05.md:20`：`不得写 stub 假函数糊弄链接`。

对照论证：

1. **区分“假成功”与“真查询/真失败”**：`query` 对不存在的 CDHash 返回 `kTCReturnNotFound` 而不是 `kTCReturnSuccess`，对存在的已真实加载缓存才返回 `kTCReturnSuccess`——这就是真实现，绝非空桩。空桩的特征是“无论输入什么都不做事却返回成功”（如 PRE-MORTEM 批评的假符号/stub 返回 0 成功）。
2. **密码学验签回调显式返回错误**：`load` 返回 `kTCReturnUnsupported` 使上层得到 `KERN_FAILURE`/`KERN_DENIED` 而非加载成功；entitlement 回调返回 `KERN_DENIED` 使权限请求得到拒绝——这正是 `tools/device flash-boot`“未实现且调用明确非零拒绝”和“不要以空桩隐藏权限失败”的精神：权限失败被如实表现为失败，不伪装成通过。
3. **不可达回调不做 NULL 指针地雷**：填充显式非 NULL 的安全失败函数，避免未来有非内核路径调用时发生不可控取指异常 panic，同时返回值不授予任何信任/权限。
4. **保留上游不变量**：原生 `img4_interface_register`/`amfi_interface_register` 的重复注册 panic 与 `trust_cache_runtime_init` 的三道 NULL/版本 panic 全部保留，符合“不放宽检查”。

---

## 4. 后续单变量实施卡拆分建议与真机观测锚点

### 4.1 最小文件白名单与 `series` 位置

- **建议新补丁（编号由 `tools/xnu-tree export` 确定性生成，严禁手工跳号）**（在含本设计的后续正式实现卡内施工）：
  - **导出编号规则（实测源码证据）**：`tools/xnu-tree:652-669` `plan_export` 取 `git rev-list --reverse <baseline>..HEAD` 的全部提交，按提交顺序对 `area` 计数器 `counters[area]` 从 0 递增（`counters[area] += 1`），文件名格式 `f"{area}/{counters[area]:04d}-{_slugify(summary)}.patch"`（`:668`；`_slugify` 在 `:628`，把 subject 中 summary 转小写非字母数字折叠为 `-`）。`export` 同时用 `series_text(pin, patches)`（`series_text` 定义在 `:188`）重写 `series`（`:691`），并删除不在 `plan.files` 中的旧 `MANAGED_PATCH_RE` 补丁文件（`export_tree` 清理循环）。
  - 因此：`main` 当前有 9 个 `core` 提交（`core/0001..0009`），在实施分支基于 `main` 追加 **1 个**提交、subject 取 **`core: builtin trust runtime interfaces`**，则 `tools/xnu-tree export` 确定性产出：
    - **`core/0010-builtin-trust-runtime-interfaces.patch`**（及配套 `core/0010-builtin-trust-runtime-interfaces.patch.license`）；
    - 若施工时 `main` **已先合入**另一个第 10 个 `core` 提交（例如调试线的 `core/0010` pmap 适配正式入 `main`），则本补丁自然顺延为 **`core/0011-builtin-trust-runtime-interfaces.patch`**。
    - 切勿在当前只有 9 个 core 提交的 `main` 上手工命名 `core/0011` 放进 `series`：下次 `export`/`verify` 会把编号重排回 `0010` 并改写 `series`，导致测试/verify 失败。按提交栈末尾追加、用 `export` 产物回填 `series` 与测试即可。
  - license 文件：`export` 自动生成 `<patch>.patch.license`（`PATCH_LICENSE_TEXT`，`tools/xnu-tree:670` 与 `:443` `.patch.license` 命名规则），内容含 `SPDX-License-Identifier: APSL-2.0`；无需手写。
  - 该 XNU 补丁内部 diff 只触及 **2 个目标路径**：
    1. 新增 `libkern/amfi/raphael_trust_runtime.c`（XNU 树内路径）；
    2. `libkern/conf/files`：在 `libkern/amfi/amfi.c \t\tstandard`（pinned `:112`）之后追加一行 `libkern/amfi/raphael_trust_runtime.c\t\tstandard`（单行插入，不移动其它行）。
  - `main` 当前 `kernel/patches/xnu-11215.81.4/series` 共 **10 条**：`link/0001` + `core/0001..0009`（含 `core/0007-reserve-physmap-twig-alignment-padding-in-l1-range.patch`、`core/0008-defer-kprintf.patch`、`core/0009-defer-printf.patch`）。新补丁在 `series` **末尾追加**（即 `core/0010-builtin-trust-runtime-interfaces.patch`，或先合入 `core/0010` 后的 `core/0011-builtin-trust-runtime-interfaces.patch`）。注意：**不要**把新 `core:` 提交插到现有 9 个 core 提交之前——那会改变后续所有 `core/` 补丁的导出编号。
  - 应用顺序：`tools/xnu-tree` 按 `series` 顺序 `git am`（`tools/xnu-tree:584` 起）。因新补丁只新增文件并在 `libkern/conf/files:112` 后加行，与 `core/0002..0009` 修改的 `bsd/conf/files`、`bsd_init.c`、`pe_kprintf.c`/`subr_prf.c` 等**完全零文件交集**，插在末尾必然 clean apply。
  - **为什么不改 `core/0001` 或 `kern_trustcache.c`**：改 `core/0001` 会触碰 guard 观测分支共享的基础适配补丁并迫使重导整个 `core/0001`，增加 `feat/overnight-m1-guard` 分支 `core/0007` 看门狗补丁重放冲突面。独立新 `core` 补丁不碰 `core/0001`、不碰 `startup.c`/`kern_trustcache.c`，对 `main` 侵入最小，且保留 `startup.c:769/772/794` 原始行号不变。
- **需同步更新的 3 处硬编码 series 测试列表**（三处当前均断言 series 精确等于 10 条列表，加新补丁后必须同步追加 `export` 产出的对应字符串，否则 `host.yml` 必红）：
  1. `tests/test_xnu_tree.py:577-592`：`test_repository_patch_skeleton_matches_pin` 内局部变量 `expected` 列表（末尾加 `"core/0010-builtin-trust-runtime-interfaces.patch",`，或届时实际的 `0011` 文件名）。
  2. `tests/test_kernel_boot_glue.py:370-381`：`XnuPatchAndModuleWiringTest.test_exported_xnu_startup_patch_and_series` 内 `self.assertEqual(series, [...])` 字面量列表（末尾同样追加）。
  3. `tests/test_storage_glue.py:307-320`：`test_module_manifest_and_patch_wiring`（起于 `:247`）内 `self.assertEqual(series, [...])` 字面量列表（末尾同样追加）。
- **guard 观测分支同步规则**：guard 分支（`feat/overnight-m1-guard`）只用于临时真机观测，其看门狗/色带 `core/0007` 实验逻辑**严禁合并回 `main`**（`docs/STATUS.md` 明确该分支 `core/0007` 不合并 `main`）。正式实现合入 `main` 后，主控若要观测真机，应在 guard 工作副本上以 cherry-pick 或 `git am` 应用同一个末尾 `core` 补丁对应的 git commit（cherry-pick 原始提交，而非依赖分支上临时编号的 `.patch` 文件名；无 `core/0001` 冲突），而不必把 guard 的 `core/0007` 带入 `main`。验证流按仓库 L 层：`./tools/check`（L0/L1）→ `tools/xnu-tree verify`（L2）→ macOS `kernel.yml` L3 编译链接（确认 `libkern/amfi/raphael_trust_runtime.c` 编入且 `kernel.macho` 链接无 undefined symbol、原生三个 panic 字符串仍在二进制中）。

### 4.2 真机最小观测锚点建议（衔接 PRE-11 §4.5 code 1..16）

PRE-11 已有 16 个锚点（`docs/post-pmap-startup-bootstrap-analysis.md` §4.5）：code 11=`startup.c:734` 后、code 12=`startup.c:766` `"trust_cache_init"` log 后且 `trust_cache_runtime_init()`（`:769`）前、code 13=`load_static_trust_cache()`（`:772`）后且在 `:774` `STARTUP_SUB_LOCKDOWN` 前、code 14=`PE_lockdown_iokit()`（`:807`）后且在 `vm_set_restrictions` 前、code 15=`bsd_autoconf()`（`bsd_init.c:803`）后、code 16=`net_init_run()`（`bsd_init.c:874`）后且 `raphael_kernel_usb_start()` 前。

**时序冲突提醒（必须优先读）**：当前主线在 `core/0010`（guard/调试线）跨过 `pmap_startup` 后仍卡在 `oslog_init_firehose`（`T-M1-63`），**尚未实机到达 code 12**。`trust_cache_runtime_init` 阻断是在 `oslog_init_firehose` 修好之后的下一个确定性 panic（静态已实锤，非猜测）。另外存在两条独立硬件时序风险：
- 离开 fastboot 后约 **55s 硬件看门狗复位**（`docs/STATUS.md:11` 记载 guard 蓝屏后约 `t=61.6s` 自动回 fastboot，扣除 boot chain 到蓝标约 6.9s，即从内核接管起算约 55s；另有未开看门狗镜像 30s 复位记录 `STATUS.md:11`）。若在 guard 链中启用看门狗 spare，**从离开 fastboot 到到达 `bsd_init` 的可预算窗口只有约 55s**。
- `IOKitInitializeTime()`（`bsd_init.c:695` → `iokit/Kernel/IOStartIOKit.cpp:73-88`）固定 `t = {30, 0}`（`:77-78`）等待 `"IORTC"` service（`:80-81` `IOService::waitForService(resourceMatching("IORTC"), &t)`，`IOService.cpp:6670` 进入 `waitForMatchingService` 在 `:6635` `SLEEPNOTIFYTO` 睡眠）。RAPHAEL 无 IORTC 驱动；当前 GIC/定时器路由未通（`HAS_GIC_V3=False`）时 deadline 定时器无法唤醒该线程 → **永久死锁**（连 30s 都等不到，但约 55s 硬件看门狗仍会在硬件层复位整机）；即便先修好 GIC 定时器，它也会阻塞 30s（到 `t≈6.9s+55s` 预算内逼近看门狗截止线）。因此后续过 trust cache 后，**RTC/GIC 定时器根因处理与 `IORTC` 资源/等待策略的优先级高于信任缓存后续扩展**：必须先保证能醒、且从内核启动到 `net_init_run` 的总耗时远小于 55s（理想 <15s），并先恢复 USB ECM/UDP 5140 通道（在 `net_init_run` 之后 `core/0004` 的 `raphael_kernel_usb_start()`）。

建议在 PRE-11 code 12..16 骨架下细化为以下**最小观测锚点组**（POST 直写 framebuffer 独立区，不依赖 OSLOG/`kprintf` 已恢复，不占新增 panic/不删检查；全部 `code`/`val8` 编号由观测分支分配，下表用局部标签 A..H 避免与 PRE-11 1..16 冲突）：

| 局部标签（建议并入编号） | 精确语句锚点（pinned `osfmk/kern/startup.c` 或 `bsd_init.c`） | 判定含义与失败判读 |
| --- | --- | --- |
| A（衔接 code 11 后，可放在 `startup.c:753` `mac_policy_initmach` 所在 `#endif` 之后或 `startup.c:766` 处） | `trust_cache_init` log 前/后、确认 `img4if`/`amfi` 全局指针值：只读 `&img4if` 内容（在 C 补丁外只读观测可在 `:766` 后临时加 extern 读取，或直接用 code 12 判生死） | 若推荐方案用 `STARTUP(CODESIGNING, ...)`，在 `startup.c:453` 后就已注册；此处 `img4if != NULL && amfi != NULL` 是正常预期（可用 `val8` 编码 bit0=`img4if!=NULL`、bit1=`amfi!=NULL`、bit2=`amfi->TrustCache.version>=2`） |
| B（与 PRE-11 code 12 重合，`startup.c:769` 前） | `kernel_bootstrap_log("trust_cache_init");` 之后、`trust_cache_runtime_init();` 之前 | B 亮而原 code 13 不亮：若已知接口已注册，则只剩 `lck_rw_init` 或 `memset` 异常（极小概率），首要怀疑写入 `__DATA_CONST` 权限或 `img4if` 结构体地址映射；若仍是 `img4 interface not available` panic，说明注册回调没跑（检查 `series` 是否含补丁、`files` 是否编译了新文件） |
| C（`trust_cache_runtime_init` 后、`load_static_trust_cache` 前） | `osfmk/kern/startup.c:770` 空行处（`trust_cache_runtime_init();` 与 `load_static_trust_cache();` 之间，或 `kern_trustcache.c:497` `lck_rw_init` 之后——推荐放 `startup.c` 行间避免改 `kern_trustcache.c`） | 越过了 `trust_cache_runtime_init` 三道 panic 与 runtime 初始化；确认 `trust_cache_rt->allowSecondStaticTC==1` 与 `allowEngineeringTC==0` 状态可用 `val8` 编码 |
| D（PRE-11 code 13 保留，`startup.c:772` 后） | `load_static_trust_cache();` 之后、`kernel_startup_initialize_upto(STARTUP_SUB_LOCKDOWN);` 之前 | 越过静态 TC 加载。预期默认 ADT 走 `unable to find chosen/memory-map` 或 `no external trust caches found` 安全返回（两条打印此时已被 `core/0008` OSLOG 前缓存捕获，待 OSLOG 通后可从 klog 核对） |
| E（细分 OSKext/lockdown 窗口，`startup.c:783` 与 `:794`） | 可选拆两点：`OSKextRemoveKextBootstrap();`（`:783`）之后；`machine_lockdown()`（`:794`）之后 | 确认 `machine_lockdown` → `arm_vm_prot_finalize`（`:1750` `__DATA_CONST` 只读与 `:1684` `__BOOTDATA` 释放）安全完成；此后接口函数指针表与 `img4if`/`amfi` 指针位于 `__DATA_CONST` 未被提前释放 |
| F（PRE-11 code 14 保留，`startup.c:807` 后） | `PE_lockdown_iokit();` 之后 | 覆盖 IOKit matching 启动 |
| G（针对 30s `IORTC` 死锁专项细分） | `bsd_init.c:695` `IOKitInitializeTime();` **之前**（`:694` 后）与 **之后**（`:696` 前）各设一个细锚点，夹住 PRE-11 code 14→15 之间 | 若“前亮后灭”：实锤卡在 `IOKitInitializeTime` 的 IORTC 30s 睡眠（无定时器唤醒时看门狗在约 55s 复位，表现为 F/G前 亮后自动回 fastboot）。这直接指导 RTC/GIC 定时器优先级处理 |
| H（PRE-11 code 15、16 保留） | code 15（`bsd_autoconf` 后，`bsd_init.c:803`）与 code 16（`net_init_run()` 后、`raphael_kernel_usb_start()` 前，`bsd_init.c:874`） | H 亮即证明信任缓存接入根因闭合且已到 USB glue 挂载点；随后观察 USB `0525:a4a1` 枚举与 UDP 5140 |

---

## 5. 模型测试说明（`tests/test_img4_amfi_trustcache_model.py`）

模型测试为纯 Python 标准库离线测试（`dataclasses`/`os`/`pathlib`/`subprocess`/`sys`/`unittest`），所有仓库文件均经 `Path(__file__).resolve().parents[1]` 读取，不访问网络、设备、仓外目录或临时缓存，也不含硬编码用户目录字面量。

建模内容：
1. `trust_cache_runtime_init` 检查矩阵：`img4if` NULL → `image4 interface not available`；`img4if` 非 NULL 且 `amfi` NULL → `amfi interface not available`；`amfi` 非 NULL 且 `TrustCache.version < 2` → `amfi interface is stale`；三者通过 → 记录 `image4RT` 存储指针（来自 `img4if->i4if_v7.runtime_default`）、断言函数回调调用数为 0。
2. `load_static_trust_cache` 分支矩阵：覆盖 `rt == NULL`、`version < 1`、无 `chosen/memory-map`、`TrustCache` 属性缺失导致 `segment_length == 0` 安全返回，及属性长度非 16、`num_caches` 不一致、静态 module `loadModule` 失败等 panic 分支与回调调用记录。RAPHAEL 默认 ADT 无 `memory-map`/`TrustCache`（与 `boot/adt/adtlib.py`、`boot/integrate.py` 实测一致）。
3. 时序不变量 `register_stage < trust_cache_runtime_init_stage < machine_lockdown_ro_stage`，覆盖 `STARTUP_SUB_LOCKDOWN` 晚于 `trust_cache_runtime_init` 的陷阱与 `machine_lockdown` 后写 `__DATA_CONST` 的陷阱。
4. 可达回调语义分类：`REAL_QUERY`/`REAL_LOAD`/`SAFE_FAIL_UNSUPPORTED` 白名单，`FAKE_SUCCESS` 或未知类别一律被 `ModelError` 拒绝；推荐常量 `TrustCache.version = TRUST_CACHE_INTERFACE_VERSION = 3`（≥2 且 ≥3）、`i4if_version = IMG4_INTERFACE_VERSION = 20`。附带一个真实内存列表的 Python `TrustCacheRuntimeModel`（按 v0/v1/v2 打包二进制模块解析、查 CDHash/UUID、计算 capabilities 与 entry 属性、`load` 恒 `kTCReturnUnsupported`），用具体字节测试“找到才成功、未找到返回 NotFound、验签加载永不假成功”。
5. **4 个子进程变异负例测试**（子进程只运行单一 `test_mutation_target_only` 方法，用环境变量 `PRE12_MUTATION_MODE` 传参，并带 `PRE12_MUTATION_DEPTH` 防递归）：
   - `unregistered_img4`：未注册 `img4if` → 模型抛 `ModelError`（输出含 `img4if`），子进程退出码非 0。
   - `stale_tc_version`：`TrustCache.version = 1` → 模型抛 `ModelError`（输出含 `TrustCache.version`），子进程非 0。
   - `fake_success_callback`：把 `TrustCache.query` 类别改为 `FAKE_SUCCESS` → 模型抛 `ModelError`（输出含 `FAKE_SUCCESS`），子进程非 0。
   - `late_registration_after_data_const`：把注册时机改到 `machine_lockdown`/`__DATA_CONST` 只读之后 → 模型抛 `ModelError`（输出含 `registration timing invariant`），子进程非 0。
6. 仓库文件契约检查（`series` 中 `core/0001..0009` 顺序、`core/0001` 的 RAPHAEL 配置不含 `config_imageboot_img4`/`XNU_MONITOR`/`CONFIG_SPTM`、CI `kernel.yml` 走 `build.sh` + `xnu-tree sync`、ADT 脚本不注入 `TrustCache`/`memory-map`、3 个 series 测试文件路径存在）及本报告关键结论字符串同步断言。

---

## 6. 未验证项与边界声明

1. 本卡为纯主机预研，未在真机运行新接口，未修改任何补丁。当前真机主线实际卡点仍在 `oslog_init_firehose`（`T-M1-63`），`trust_cache_runtime_init` 的 `image4 interface not available` panic 来自 pinned 源码与 CI 镜像字符串静态证明，真机首次实证需等前置 OSLOG 阻塞解除后在锚点 A/B 观察。
2. 方案 A 中的真实 C 链表/模块解析代码尚未在 L3 macOS CI 编译；其所需的 `TrustCache/API.h`/`Types.h`/`RawTypes.h`/`Return.h` 签名与宏值均取自 CI 同流程恢复的 `xnu-8796.101.5` 版本头文件核对（如 `buildTCRet`、`kTCReturn*`、`TrustCacheEntry1/2_t`、`TCReturn_t` 32 位布局）。正式实现卡应在 L3 编译时用 `-Wall -Werror`（XNU 默认警告集）验证无 `-Wpacked` 地址警告（访问 packed 结构体字段时先取标量值再赋值指针，不对 packed 字段成员取地址）。
3. 若未来在 `/chosen/memory-map` 中真实提供非空 `TrustCache` 属性：静态模块会走我们真实的 `loadModule` 解析 v0/v1/v2 模块头；未识别的更高版本模块（如 `version > 2`）会被 `loadModule` 以 `kTCReturnInvalidModule`/`Unsupported` 拒绝并触发 XNU 原生 `:1144` 静态加载失败 panic——这是诚实的格式失败，届时需先确认模块版本再扩展解析器。
4. iOS 用户态 `launchd`/`execve` 完整代码签名与 entitlement 强制（含 AMFI MAC 策略、CoreTrust 证书链、CoreEntitlements 加速）**不在**本方案能力内；当前无 MAC 策略时空 `mac_*` 钩子对 `cs_allow_invalid` 返回不拦截，正式引入用户态执行前必须由 M2 专门任务闭合安全模型（不得把本方案当作“AMFI 已完整可用”的依据）。
