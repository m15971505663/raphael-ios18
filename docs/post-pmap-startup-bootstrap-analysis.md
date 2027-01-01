# 跨过 `pmap_startup` 后至 `bsd_init` `net_init_run()` 启动序列与卡点预研（T-M1-PRE-11）

> 纯主机只读源码取证与阶段/门槛模型。本卡未修改任何既有源码、补丁、manifest、`board.toml`、任务卡状态或测试板文件；未触碰手机/队列/`fastboot`/`adb`/`tools/device`；未合并或 push `main`。只新建本报告和 `tests/test_post_pmap_startup_bootstrap_model.py`。
> 配套模型测试：`tests/test_post_pmap_startup_bootstrap_model.py`（纯标准库 `unittest`，离线运行，只读本仓 `kernel/patches/` 与 `boot/`，不依赖 `/tmp` 或仓外路径）。
>
> **引用约定**：pinned XNU 为 `xnu-11215.81.4`，commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`（`pins/xnu.toml:19`）。下文 `<path>:<行号>` 未标注时均指 pinned 未打补丁源码行号；`core/0001 补丁:行号` 指本仓 `kernel/patches/xnu-11215.81.4/core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch` 的文件行号；`<XNU_BARE>` 代指只读 bare 仓。跨引既有报告：`docs/post-arm-vm-init-startup-analysis.md`（下称 PRE-09）、`docs/gic-timer-route-analysis.md`（下称 PRE-04）、`docs/usb-ecm-udp-log-readiness.md`（下称 PRE-08）、`docs/arm-vm-init-mmu-analysis.md`（下称 PRE-07）。已核实宏结论直接复用 PRE-09 §0.2，不推翻。
>
> **构建表旁证**：对 CI 产出的 `<CI_KERNEL_MACHO>` 只读解析 Mach-O `__BOOTDATA,__init_entry_set`（每条 24 字节：`u32 subsystem; u32 rank; u64 func; u64 arg`，pinned `osfmk/kern/startup.h:767-772`），共 2844 条；本文用其**核对** RAPHAEL 实际编译进内核的 `STARTUP` 条目数量与宏裁剪结论（证据记录在 `<worktree>/artifacts/pre11-post-pmap/`，测试不依赖该二进制）。各子系统条数（subsystem 编号）：KMEM(6)=17、ZALLOC(7)=129、KTRACE(8)=1、PERCPU(9)=56、EVENT(10)=1、CODESIGNING(11)=1、OSLOG(12)=5、MACH_IPC(13)=42、THREAD_CALL(14)=6、SYSCTL(15)=1735、EXCLAVES(16)=0、EARLY_BOOT(17)=12、LOCKDOWN/其它=0（无 LOCKDOWN 注册条目；`__init_entry_set` 中不存在 `subsystem == 0xffffffff` 的条目）。

---

## 0. 适用状态与关键宏前提

### 0.1 起点状态与优先级

本卡服务 `T-M1-PRE-10` 卡点 `pmap_startup`/`vm_mem_bootstrap` 修复之后的下一段路径。`vm_mem_bootstrap`（`osfmk/vm/vm_init.c:103-146`）内的调用顺序是：

| pinned 位置 | 语句 | 结果/状态 |
| --- | --- | --- |
| `osfmk/vm/vm_resident.c:1087` | `kernel_startup_initialize_upto(STARTUP_SUB_PMAP_STEAL);`（由 `vm_page_bootstrap` 调用） | 执行 subsystem 5（PMAP_STEAL）：`cpu_data_startup_init`（`osfmk/arm/cpu_common.c:747`）、`vm_map_steal_memory`（`osfmk/vm/vm_map.c:1444`）、`socd_client_init`（`osfmk/kern/socd_client.c:87`）、`bump_static_counter`（`bsd/kern/counter_test.c:63`，DEV 变体相关）等 |
| `osfmk/vm/vm_init.c:132` | `kmem_init(start, end);` | 建立 `kernel_map`/kmem 基础 |
| `osfmk/vm/vm_init.c:134` | `kernel_startup_initialize_upto(STARTUP_SUB_KMEM);` | 执行 subsystem 6（17 条）；`kmem_alloc` 可用 |
| `osfmk/vm/vm_init.c:139` | `kernel_startup_initialize_upto(STARTUP_SUB_ZALLOC);` | 执行 subsystem 7（129 条）；`zalloc`/`kalloc` 可用；`startup_phase = 7` |
| `osfmk/kern/startup.c:453` | `kernel_startup_initialize_upto(STARTUP_SUB_OSLOG);` | 依次执行 subsystem 8..12（KTRACE/PERCPU/EVENT/CODESIGNING/OSLOG） |

每次 `kernel_startup_initialize_upto` 的循环把 `startup_phase` 设为 `cur->subsystem - 1` 后调用回调（`osfmk/kern/startup.c:409-411`），全部完成才写 `startup_phase = upto`（`:420`）。因此 **OSLOG 回调执行期间 `startup_phase == 11`（CODESIGNING）**，返回后才是 `12`（OSLOG）；`kernel_startup_bootstrap` 结束时为 3（LOCKS），`arm_init.c:580` 后为 4（KPRINTF），进入 `kernel_bootstrap` 后由 `vm_mem_bootstrap` 推进到 7，再由 `:453` 推进到 12。

### 0.2 RAPHAEL 宏结论（复用 PRE-09 §0.2 并补充本段所需项）

| 宏 | RAPHAEL 取值 | 依据 |
| --- | --- | --- |
| `RAPHAEL` / `NO_MONITOR` / `NO_ECORE` / `__ARM_PAN_AVAILABLE__` / `ARM_ARCH_TIMER` | 定义（`NO_MONITOR=1`、`ARM_ARCH_TIMER` 无值宏） | `core/0001 补丁:815-832`（`RAPHAEL.h`）；`board_config.h` RAPHAEL 块 `core/0001 补丁:853-870` |
| `HAS_GIC_V3` | **未定义（0）** | `RAPHAEL.h` 与 `board_config.h` RAPHAEL 块均无；`docs/gic-timer-route-analysis.md:50`；`pe_fiq.c:173-176` 因此只编译空 `pe_init_fiq()` |
| `USE_APPLEARMSMP` / `HAS_IPI` / `HAS_CLUSTER` | 未定义（0） | `core/0001 补丁:853-870` 未定义；PRE-09 §0.2 |
| `APPLE_ARM64_ARCH_FAMILY` | 未定义（0） | `RAPHAEL.h` 不包含 `apple_arm64_common.h`；`core/0001 补丁:400-408` 编译宏无 `-DAPPLE_ARM64_ARCH_FAMILY` |
| `XNU_MONITOR` / `MONITOR` / `KERNEL_INTEGRITY_KTRR` / `KERNEL_INTEGRITY_CTRR` / `KERNEL_INTEGRITY_WT` | 均未定义（0） | `RAPHAEL.h` 与 `board_config.h` RAPHAEL 块均未定义；`apple_arm64_common.h:46-59` 只在 `HAS_KTRR`/`HAS_CTRR`/`MONITOR` 等成立时定义这些宏，且 RAPHAEL 不包含该头；另 `core/0001 补丁:579-590` 明确 RAPHAEL 无 `XNU_MONITOR` |
| `CONFIG_SPTM` | 0 | `makedefs/MakeInc.def:33`（pinned）`SPTM_ENABLED_SOCS_MacOSX = t8132`；RAPHAEL 不在其中；PRE-09 §0.2 |
| `CODE_SIGNING_MONITOR` / `CODE_SIGNING_MONITOR_PREFIX` | **0 / `xnu`** | `osfmk/vm/pmap_cs.h:70-76`：`CONFIG_SPTM=0`、`XNU_MONITOR=0` → `PMAP_CS_PPL_MONITOR=0`；`bsd/sys/code_signing_internal.h:43-58`：二者均 0 → `CODE_SIGNING_MONITOR 0`、前缀 `xnu` |
| `MACH_ASSERT` | **0（RELEASE）** | `MASTER.arm64.raphael`：`KERNEL_RELEASE = [ KERNEL_BASE ]`、`KERNEL_BASE` 不含 `mach_assert`（`core/0001 补丁:134-136`）；CI 产物名为 `kernel.release.raphael`（`.github/workflows/kernel.yml:172-173`）；PRE-09 §0.2 |
| `DEVELOPMENT` / `DEBUG` | 0 / 0 | 同上；RELEASE 变体 |
| `KPERF` | 1（编译） | `PERF_DBG_BASE` 含 `kperf`、`PERF_DBG_RELEASE` 含 `PERF_DBG_BASE`（`core/0001 补丁:174-175`）；CI 表及 PRE-09 §0.2；`arm_init.c:652-655` 与 `startup.c:816-818` 会执行 |
| `CONFIG_MACF` | 1 | `SECURITY_BASE` 含 `config_macf`（`core/0001 补丁:196`）；`mac_policy_init`/`mac_policy_initbsd` 编译（CI 二进制含 `MAC Framework successfully initialized` 字符串） |
| `CONFIG_COALITIONS` | 1 | `MACH_BASE` 含 `config_coalitions`（`core/0001 补丁:177`） |
| `CONFIG_THREAD_GROUPS` | 1 | `osfmk/arm64/proc_reg.h:84` `#define CONFIG_THREAD_GROUPS 1` |
| `CONFIG_SCHED_SFI` | 1 | `SCHED_BASE` 含 `config_sched_sfi`（`core/0001 补丁:181`） |
| `CONFIG_DTRACE` | 1 | `PERF_DBG_BASE` 含 `config_dtrace`（`core/0001 补丁:174`） |
| `CONFIG_TELEMETRY` / `CONFIG_BTI_TELEMETRY` | 1 / 1 | `MACH_BASE` 含 `config_telemetry`（`core/0001 补丁:177`）；`SECURITY_RELEASE = [ SECURITY_BASE config_bti_telemetry ]`（`:196-197`） |
| `CONFIG_XNUPOST` | 0 | 只在 `KERNEL_DEV`/`KERNEL_DEBUG`（`core/0001 补丁:136-137`），RELEASE 不含 |
| `CONFIG_EXCLAVES` / `TIGHTBEAM` | 0 | `config/Makefile` 对 RAPHAEL 跳过 `Private.Tightbeam.exports` 并注明 Tightbeam/exclaves not built（`core/0001 补丁:243-247`）；CI 表 EXCLAVES=0 |
| `CONFIG_PROB_GZALLOC` | 0 | 只在 `VM_DEV`/`VM_DEBUG` 含 `pgzalloc`（`core/0001 补丁:191-193`），RELEASE 不含；`zalloc.c:5167` 包住 `pgz_init` |
| `CONFIG_DEFERRED_RECLAIM` | 1 | `VM_BASE` 含 `config_deferred_reclaim`（`core/0001 补丁:190`） |
| `CONFIG_IOTRACE` / `CONFIG_KCOV` | 0 / 0 | `config_iotrace` 只在 `PERF_DBG_DEV/DEBUG`（`core/0001 补丁:176-177`）；KCOV 在 KASAN/VM_KASAN 变体（`:193`） |
| `SOCKETS` / `IOKIT` / `MACH_BSD` / `MACH_KDP` | 1 / 1 / 1 / 1 | `NETWORKING` 含 `inet`（`core/0001 补丁:170`，`config/MASTER:101` `options SOCKETS # <inet>`）；`IOKIT_RELEASE`/`BSD_RELEASE`/`PERF_DBG_BASE` 含对应项（`:148-175`） |
| `ALTERNATE_DEBUGGER` | 0（当前 CI 二进制未见其字符串） | `options ALTERNATE_DEBUGGER # <alternate_debugger>` 受特性属性裁剪；当前构建不含 |
| `XNU_HANDLE_MCC` | 未定义（0） | 只在 Apple SoC 的 `window` `board_config.h` 分支定义（如 pinned `board_config.h:48,75,...`，不在 RAPHAEL 块）；`ecc_logging.c:110-215` 因此不编译 `mcc_logging_init` |
| `XNU_TARGET_OS_OSX` | 1 | 构建配置为 `MASTER.arm64.MacOSX` 派生 `MASTER.arm64.raphael`（`core/0001 补丁:31-35,97`） |
| `__arm64__` / `__x86_64__` | 1 / 0 | `MACHINE_FLAGS_ARM64_RAPHAEL`（`core/0001 补丁:408`）、`makedefs/MakeInc.def:78-85` |

**断言语义澄清（`MACH_ASSERT=0`）**：

- `assert(...)` 与 `assertf(...)`：`osfmk/kern/assert.h:94-156` 中非 `MACH_ASSERT` 分支定义为 `((void)0)`，即 RELEASE 下 **两者都消失**（`assertf` 也消失，不能把 `assertf` 当 panic）。
- `panic(...)` / `panic_plain(...)`：`osfmk/kern/debug.h:616-627` 始终有效；`panic_plain` 只是不追加 `@file:line` 后缀的 `(panic)(...)` 调用。
- `VERIFY(EX)`：`bsd/sys/mcache.h:54-55` 定义为 `(void)(__probable((EX)) || assfail(...))`，**始终有效**，`assfail` 在 `bsd/kern/uipc_socket.c:8225` 触发致命失败（abortlike）。`bsd/skywalk/core/skywalk_common.h:61-67` 的 `VERIFY` 调用 `SK_ABORT`（`__builtin_trap`）。
- `static_assert` / `_CASSERT`：编译期，始终有效。

---

## 1. `STARTUP` 注册表实际清单（`STARTUP_SUB_KMEM(6)` 到 `STARTUP_SUB_LOCKDOWN`）

### 1.1 宏展开与排序机制

- 枚举 `startup_subsystem_id_t` 为 `uint32_t` 连续值 `0..17` 再加特殊 `STARTUP_SUB_LOCKDOWN = ~0u`（`osfmk/kern/startup.h:58-82`），数值：TUNABLES=1、TIMEOUTS=2、LOCKS=3、KPRINTF=4、PMAP_STEAL=5、KMEM=6、ZALLOC=7、KTRACE=8、PERCPU=9、EVENT=10、CODESIGNING=11、OSLOG=12、MACH_IPC=13、THREAD_CALL=14、SYSCTL=15、EXCLAVES=16、EARLY_BOOT=17、LOCKDOWN=`0xffffffff`。
- `STARTUP`/`STARTUP_ARG` 展开为 `static const struct startup_entry`，放入 `STARTUP_HOOK_SEGMENT,STARTUP_HOOK_SECTION`（内核 `__BOOTDATA,__init_entry_set`，`startup.h:147-165,755-772`）；`STARTUP` 的 rank 为 0-based，`STARTUP_RANK_NTH(n)` 宏未带括号会影响优先级，但常规用 `FIRST..FOURTH/MIDDLE/LAST`（`startup.h:128-139`）。同一 `(subsystem,rank)` 的条目在 `qsort` 比较器中相等（`startup.c:249-257`），**相对顺序未定义**（不要依赖同 rank 回调间顺序）。
- `kernel_startup_bootstrap`（`startup.c:262-285`）排序后只推进到 `STARTUP_SUB_LOCKS`；之后按点调用 `kernel_startup_initialize_upto`（`:397-421`）。每个回调执行前 `startup_phase = subsystem - 1`，若回调卡死/panic 会停在 `phase = subsystem - 1`。
- 宏生成家族：`SYSCTL_DECL/SYSCTL_NODE/SYSCTL_*` 通过 `bsd/sys/sysctl.h:407-443` 的 `__STARTUP_ARG(sysctl_*, __LINE__, SYSCTL, STARTUP_RANK_MIDDLE, sysctl_register_oid_early, ...)` 每个 OID 生成一条（占 SYSCTL 1735 条绝大部分）；`ZONE_INIT`/`ZONE_DECLARE`/`ZONE_VIEW_DEFINE`/`ZONE_SITE` 通过 `osfmk/kern/zalloc.h:1774,2049,2536,2571` 生成 `zone_create_startup`/`zone_view_startup_init`/`__zone_site_register`；`KALLOC_HEAP_DEFINE` 通过 `osfmk/kern/kalloc.h:186` 生成 `kheap_startup_init`；`KMEM_RANGE_REGISTER_STATIC/DYNAMIC` 通过 `osfmk/vm/vm_kern_xnu.h:383-394` 生成 `kmem_range_startup_init`（共 13 处展开：`iokit/Kernel/IOLib.cpp:171-177`×4、`bsd/kern/bsd_init.c:416`、`bsd/dev/unix_startup.c:140,222`、`osfmk/ipc/ipc_init.c:141,143`、`osfmk/kern/zalloc.c:10466-10467`、`osfmk/vm/vm_compressor.c:988`、`osfmk/arm/io_map.c:69`）；`IPC_KOBJECT_DEFINE` 通过 `osfmk/kern/ipc_kobject.h:224` 生成 `ipc_kobject_register_startup`；`SCALABLE_COUNTER_DEFINE` 通过 `osfmk/kern/counter.h:130-134` 生成 `scalable_counter_static_init`；`EVENT_REGISTER_HANDLER` 通过 `startup.h:831-836` 生成 `event_register_handler`；`SMR_DOMAIN_DEFINE` 通过 `osfmk/kern/smr.h:847` 生成 `__smr_domain_init`；`SKYWALK` 标签宏通过 `bsd/skywalk/core/skywalk_common.h:907` 生成 `__sk_tag_make`。
- **计数核对**：本节“NAMED”表列出所有有名回调；`宏家族` 给出生成点与 CI 表实际展开后的总条数。固定子系统计数与 CI `__init_entry_set` 完全一致：KMEM 4 显式 + 13 `kmem_range_startup_init` = 17；PERCPU 1 + 55 `scalable_counter_static_init` = 56；MACH_IPC 8 显式 + 34 `ipc_kobject_register_startup` = 42；OSLOG 5（`oslog_init_msgbuf` 被 `CONFIG_XNUPOST=0` 裁掉）；THREAD_CALL 6（`mcc_logging_init` 被 `XNU_HANDLE_MCC=0` 裁掉）；EARLY_BOOT 12；EXCLAVES/LOCKDOWN 0。

### 1.2 按 subsystem 的有名回调与依赖/风险

说明：`ADT` 列中的 `/chosen`、`/defaults` 均指 `SecureDTLookupEntry`/`SecureDTGetProperty`（`SecureDTLookupEntry(NULL,"/defaults",...)`），`PE_get_default` 先查 `/defaults`，失败回退到 `IODTGetDefault`（要求 `PE_init_iokit()` 已执行，`pexpert/gen/bootargs.c:507-547`、`iokit/Kernel/IODeviceTreeSupport.cpp:378-407`）。`boot-arg` 指 `PE_parse_boot_argn`。`stram` 只在 `WITH_CLASSIC_S2R`（未定义=0）的 `sleep_token_buffer_init` 使用（`osfmk/arm64/cpu.c:1268-1290`，不编译）；`consistent-debug` 只在 `arm_init.c:576` 的 `PE_consistent_debug_inherit` 读取（`pexpert/arm/pe_consistent_debug.c:74-91`，在 `arm_vm_init` 之后、`pmap_startup` 之前，**不在本段任何 STARTUP 回调中**）。

#### KMEM（6，17 条）

| rank | 回调 | 源文件:行号 | ADT / boot-arg / 风险 |
| --- | --- | --- | --- |
| FIRST | `zone_set_map_sizes` | `osfmk/kern/zalloc.c:10459` | 无 ADT；读 `zsize` 等 boot-arg（`zalloc.c:10395`）；依赖 `kmem_init` 已完成（`vm_init.c:132`） |
| FIRST | `vm_compressor_set_size` | `osfmk/vm/vm_compressor.c:986` | 无 ADT；根据内存大小设置压缩器参数 |
| SECOND | `kmem_range_startup_init`（×13 展开） | `osfmk/vm/vm_kern_xnu.h:383-394` | 纯内存范围注册（`kmem_suballoc` 占位）；不碰硬件；依赖 `kernel_map` 与 `vm_page_bootstrap` 的物理页账本 |
| THIRD | `kmem_range_init` | `osfmk/vm/vm_kern.c:4015` | 初始化 kmem sizeclass 前端；依赖上一步范围已注册；无 ADT |
| LAST | `io_map_init`（arm 实现） | `osfmk/arm/io_map.c:81` | 初始化 `io_range` 子映射，供后续 `ml_io_map` 的 kmem 阶段路径使用（`io_map.c:88-133`）；**本步之前** `io_map` 走早期 `virtual_space_start`+`pmap_map_bd` 路径（PRE-04 §3.2.3），本步之后走 `kmem_alloc` |

#### ZALLOC（7，129 条）

| rank | 回调 | 源文件:行号 | ADT / boot-arg / 风险 |
| --- | --- | --- | --- |
| FIRST | `zone_init` | `osfmk/kern/zalloc.c:10570` | 建立所有静态 zone；无 ADT；要求 KMEM 范围已建立 |
| FIRST | `kmem_log_init` | `osfmk/vm/vm_kern.c:4028` | 初始化 kmem 日志；无 ADT |
| FIRST | `vm_btlog_init` | `osfmk/vm/vm_resident.c:9601` | btlog zone 初始化；无 ADT |
| SECOND | `zleak_init` | `osfmk/kern/zalloc.c:3508` | 依赖 `zlog` 等 boot-arg（`:3307,3323`）；不碰硬件 |
| SECOND | `vm_kernel_boostraped` | `osfmk/vm/vm_map.c:1459` | 标记 kernel_map 引导完成；无 ADT |
| SECOND | `vm_page_module_init` | `osfmk/vm/vm_resident.c:1694` | 页模块初始化；无 ADT |
| THIRD | `kalloc_init` | `osfmk/kern/kalloc.c:2005` | 建立 kalloc 类型区/heap；依赖 `kmem_log_init` 等；无 ADT |
| FOURTH | `zone_create_startup`（宏家族，主体条数） | `osfmk/kern/zalloc.h:1774,2536` | 每个 `ZONE_INIT/ZONE_DECLARE` 一条；纯内存；无 ADT |
| FOURTH | `thread_zone_startup` | `osfmk/kern/thread.c:259` | 线程 zone 初始化；无 ADT |
| MIDDLE | `zone_view_startup_init`（宏家族） | `osfmk/kern/zalloc.h:2049` | 每个 `ZONE_VIEW_DEFINE` 一条；纯内存 |
| MIDDLE | `kheap_startup_init`（宏家族） | `osfmk/kern/kalloc.h:186` | 每个 `KALLOC_HEAP_DEFINE` 一条；纯内存 |
| MIDDLE | `vm_compressor_slots_init` | `osfmk/vm/vm_compressor_pager.c:707` | 纯内存；无 ADT |
| MIDDLE | `vm_rtfault_record_init` | `osfmk/vm/vm_fault.c:379` | 纯内存；无 ADT |
| MIDDLE | `__zone_site_register`（宏家族） | `osfmk/kern/zalloc.h:2571` | 纯内存 |
| LAST | `__smr_domain_init`（宏家族） | `osfmk/kern/smr.h:847` | 每个 `SMR_DOMAIN_DEFINE` 一条；纯内存 |
| LAST | `__btlib_init` | `osfmk/kern/btlog.c:672` | 纯内存；无 ADT |
| LAST | `vm_page_delayed_work_init_ctx` | `osfmk/vm/vm_pageout.c:5731` | 纯内存；无 ADT |
| LAST | `vm_paging_map_init` | `osfmk/vm/vm_pageout.c:9010` | 纯内存；无 ADT |
| LAST | `devzerobuf_init` | `bsd/dev/mem.c:263` | 纯内存；无 ADT |
| LAST | `kauth_cred_init` | `bsd/kern/kern_credential.c:3417` | 纯内存；无 ADT |
| LAST | `__sk_tag_make`（宏家族，`SKYWALK=1`） | `bsd/skywalk/core/skywalk_common.h:907` | 每个 skywalk tag 一条；纯内存 |

> 说明：`zalloc` 家族没有显式 panic；主要风险是 `kmem_alloc`/`zalloc` 在 `vm_mem_bootstrap` 之后仍返回 `KERN_RESOURCE_SHORTAGE` 或 `zone_init` 前对未就绪 zone 的误用。CI 表 ZALLOC=129 条与上述宏展开家族总和相符（此处模型测试只对有名回调做名称/门控断言，总数由本条 CI 表旁证记录）。

#### KTRACE（8，1 条）

| rank | 回调 | 源文件:行号 | 依赖/风险 |
| --- | --- | --- | --- |
| FIRST | `ktrace_startup` | `bsd/kern/kern_ktrace.c:165` | `#if CONFIG_CPU_COUNTERS`（RAPHAEL `CPU_COUNTERS_BASE` 为空，不执行 `kpc_init`）；`KPERF=1` 调 `kperf_init()`；`kdebug_startup()`（`bsd/kern/kdebug.c`）只做内存/锁初始化，无 ADT/硬件访问 |

#### PERCPU（9，56 条）

| rank | 回调 | 源文件:行号 | 依赖/风险 |
| --- | --- | --- | --- |
| SECOND | `scalable_counter_static_init`（宏家族，55 处 `SCALABLE_COUNTER_DEFINE`） | `osfmk/kern/counter.h:130-134` | 为每个 per-cpu 计数器分配 percpu 存储；依赖 `zalloc_percpu`（ZALLOC 已完成）；无 ADT |
| LAST | `recount_startup` | `osfmk/kern/recount.c:153` | 建立 recount 状态；纯内存 |

#### EVENT（10，1 条）

| rank | 回调 | 源文件:行号 | 依赖/风险 |
| --- | --- | --- | --- |
| FIRST | `event_register_handler`（由 `EVENT_REGISTER_HANDLER(ZONE_EXHAUSTED, mbuf_zone_exhausted)` 展开 1 条，`bsd/kern/uipc_mbuf.c:8194`） | `osfmk/kern/startup.h:831-836` | 纯链表注册；无 ADT/硬件 |

#### CODESIGNING（11，1 条）

| rank | 回调 | 源文件:行号 | 依赖/风险 |
| --- | --- | --- | --- |
| FIRST | `cs_init` | `bsd/kern/kern_cs.c:161-190` | 解析 boot-arg `cs_enforcement_disable`/`cs_enforcement_panic`/`cs_relax_platform_task_ports`/`cs_debug`/`cs_library_val_enable`（`SECURE_KERNEL` 若定义则整段不编译；`PE_i_can_has_debugger` 仅用于判断，不访问 ADT）；无硬件访问、无 panic 路径；`MACH_ASSERT=0` 下 cs 断言不生效 |

#### OSLOG（12，5 条实际编译；`oslog_init_msgbuf` 被 `CONFIG_XNUPOST=0` 裁掉）

| rank | 回调 | 源文件:行号 | 依赖/内存/风险 |
| --- | --- | --- | --- |
| FIRST | `oslog_init` | `libkern/os/log.c:298-312` | 调 `atm_get_diagnostic_config()`（`osfmk/atm/atm.c:112-115`），该值来自 `atm_init`（`startup.c:451` 在 upto OSLOG 之前）：先 `PE_parse_boot_argn("atm_diagnostic_config")`，否则 `PE_get_default("kern.atm_diagnostic_config")`（读取 `/defaults` 属性，缺失返回 FALSE 采用默认 0；另 `atm_init` 之前还查 `/defaults` `kern.disable_atm` 与 boot-arg `-disable_atm`，均无 panic）；`!oslog_disabled` 时做 `smr_hash_init(&os_log_cache, OS_LOG_SUBSYSTEM_MAX_CNT/4)` 的纯内存初始化 |
| SECOND | `oslog_init_logmem` | `libkern/os/log.c:316-336` | `logmem_required_size(OS_LOGMEM_BUF_ORDER, OS_LOGMEM_MIN_LOG_ORDER)` 后 `kmem_alloc(kernel_map, ..., size+2 pages, KMA_KOBJECT|KMA_PERMANENT|KMA_ZERO|guard...)`（`:326-328`）；**KMA_NOFAIL 缺失**但失败只打印 `Long logs support disabled` 不 panic（`:332-334`）；依赖 KMEM/ZALLOC 已就绪与 `kernel_map` 可分配；无 ADT |
| SECOND | `oslog_init_firehose` | `bsd/kern/subr_log.c:501-534` | 读 boot-arg `firehose_chunk_count`/`firehose_io_pages`（`:510-515），非法配置回退默认（`:516-520`）；`size = chunk_count * FIREHOSE_CHUNK_SIZE`（`FIREHOSE_CHUNK_SIZE=4096`，`libkern/firehose/chunk_private.h:30`）；`kmem_alloc` 大小 `size + ptoa(2)`（含首尾 guard 页，`KMA_NOFAIL`）到 `kernel_firehose_addr`，再调 `__firehose_buffer_create`（`:521-529`）；**不读 ADT**；内存需求约默认 chunk 数×4 KiB+2 页，且 `KMA_NOFAIL` 依赖可用物理页 |
| SECOND | `oslog_init_log_queues` | `libkern/os/log_queue.c:632-670` | 读 `lq_size_order`（默认 `LQ_DEFAULT_SZ_ORDER=15`=32 KiB/slot，`log_queue.c:38`，`TUNABLE` 在 `:124`）、`lq_nslots`（默认 8，`:44,125`）；`percpu_foreach(lq, oslog_queue)` 为每个 CPU 分配 `round_page(logmem_required_size(...))` 槽位（`log_queue_init_memory`，`:620-627`），并 `thread_call_allocate(...)`（`:659`）。**注意**：`thread_call_zone` 已在 ZALLOC 阶段建立，`thread_call_allocate` 只做 `zalloc(thread_call_zone)`（`osfmk/kern/thread_call.c:1020`）并写回调字段，不依赖 THREAD_CALL 子系统的 `thread_call_initialize`（后者要到 `kernel_bootstrap_thread:643` 才跑）；分配失败 `log_queue_buffer_alloc` 返回 NULL 只使 slot 数减少（`log_queue.c:620-622`），不 panic；内存量 `MAX_CPUS+1` 量级 per-CPU 槽（`for_each` 覆盖 8 核，默认 8 槽×32 KiB/核≈2 MiB） |
| SECOND | `oslog_stream_init` | `bsd/kern/subr_log_stream.c:1032-1058` | 只计算 `log_stream_size`/`cache_size` 与 `log_stream.ls_blk_count` 并初始化 spinlock，无大内存分配；`LOG_STREAM_VERIFY` 在 `DEVELOPMENT||DEBUG` 才打印 |
| SECOND（**未编译**） | `oslog_init_msgbuf` | `bsd/kern/subr_log.c:835-845` | 整个函数在 `#ifdef CONFIG_XNUPOST`（`:799-847`）；RELEASE `CONFIG_XNUPOST=0` 不编译；若编译，仅在 `msgbuf` boot-arg 存在时调 `log_setsize()`，其中 `kalloc_data(size, Z_WAITOK|Z_ZERO)` 可能大分配（`:603-618`），无 ADT |

> **OSLOG 阶段特别提示**：(1) 回调执行时 `startup_phase == 11`（`CODESIGNING`），`os_log/is_oslog` 中 `startup_phase < STARTUP_SUB_EARLY_BOOT` 的保护判断仍为真；(2) 同 rank=SECOND 的回调之间相对顺序未定义（`qsort` 对相等键不保证稳定），但五者相互独立；(3) `oslog_init_firehose` 的 `kmem_alloc(size+2 pages, KMA_NOFAIL)` 与 `oslog_init_logmem` 的失败退路不同，前者在 `kernel_map` 范围/页可用性不足时可能 `panic`（`kmem_alloc` 的 `KMA_NOFAIL` 行为），是 OSLOG 段最值得观测的内存需求点；(4) `kernel.macho` 中 `__os_log` 段大小 0x2a396（约 169 KiB）属于静态镜像，不依赖本阶段。

#### MACH_IPC（13，42 条）

| rank | 回调 | 源文件:行号 | 依赖/风险 |
| --- | --- | --- | --- |
| FIRST | `bank_init` | `osfmk/bank/bank.c:214` | 纯内存/锁；无 ADT |
| FIRST | `ipc_voucher_init` | `osfmk/ipc/ipc_voucher.c:188` | 纯内存/锁；无 ADT |
| FIRST | `user_data_attr_manager_init` | `osfmk/ipc/ipc_voucher.c:2735` | 纯内存；无 ADT |
| FIRST | `waitq_bootstrap` | `osfmk/kern/waitq.c:670` | **读 boot-arg `wqsize`**（`waitq.c:636`）；根据 `thread_max`/boot-arg 设置 waitq hash 大小；无 ADT；无硬件 |
| FIRST | `mig_init` | `osfmk/kern/ipc_kobject.c:296` | MIG 表初始化；纯内存 |
| FIRST | `ipc_kobject_register_startup`（宏家族，34 条展开） | `osfmk/kern/ipc_kobject.h:224` | 每个 `IPC_KOBJECT_DEFINE` 一条；纯内存/链表 |
| FIRST | `ipc_pthread_priority_init` | `osfmk/voucher/ipc_pthread_priority.c:122` | 纯内存；无 ADT |
| LAST | `ipc_importance_init` | `osfmk/ipc/ipc_importance.c:3813` | 创建 delayed drop queue/锁/端口；无 ADT |
| LAST | `ipc_init` | `osfmk/ipc/ipc_init.c:204` | 创建 `ipc_kernel_map`/`ipc_kernel_copy_range`（`ipc_init.c:141-143` 的 KMEM_RANGE 注册在 KMEM 阶段已完成）；`ipc_init` 内做 `kmem_suballoc`；无 ADT |

#### THREAD_CALL（14，6 条实际编译；`mcc_logging_init` 被 `XNU_HANDLE_MCC=0` 裁掉）

| rank | 回调 | 源文件:行号 | 依赖/风险 |
| --- | --- | --- | --- |
| FIRST | `thread_call_initialize` | `osfmk/kern/thread_call.c:551` | 创建 `thread_call_daemon` 内核线程：`kernel_thread_start_priority` 失败即 **`panic("thread_call_initialize failed (%d)")`**（`:543-547`）；纯软件，不读 ADT |
| MIDDLE | `ipc_importance_thread_call_init` | `osfmk/ipc/ipc_importance.c:3835` | `thread_call_allocate` 失败时 **`panic("ipc_importance_init")`**（`:3831-3833`）；纯内存 |
| MIDDLE | `work_interval_subsystem_init` | `osfmk/kern/work_interval.c:533` | mpsc daemon queue 初始化；纯内存 |
| MIDDLE | `vm_analytics_init` | `osfmk/vm/analytics.c:278` | 分配并调度 analytics thread call；纯内存 |
| MIDDLE | `unp_gc_setup` | `bsd/kern/uipc_usrreq.c:228` | 分配 delayed drop thread call；纯内存；`SOCKETS=1` 才编译 |
| LAST | `__smr_cpu_init_thread` | `osfmk/kern/smr.c:2048` | 为 master CPU 建立 SMR worker 线程（`__smr_cpu_init_thread` 内可能线程启动）；纯软件 |
| MIDDLE（未编译） | `mcc_logging_init` | `osfmk/kern/ecc_logging.c:213` | 位于 `#if XNU_HANDLE_MCC`（`:110-215`）；RAPHAEL 未定义 `XNU_HANDLE_MCC` |

#### SYSCTL（15，1735 条，其中约 1727 条为 `SYSCTL_*` 宏展开）

| rank | 回调 | 源文件:行号 | 依赖/风险 |
| --- | --- | --- | --- |
| FIRST | `parse_bsd_args`（若 `PSEUDO`？实际登记为 TUNABLES，不计入本段；仅列 SYSCTL 中有名项） | — | — |
| MIDDLE | `sysctl_load_devicetree_entries`（本仓 `core/0006` 在同函数增设 `raphael-boot-version`/`raphael-kernel-sha256` 读取） | `bsd/kern/kern_mib.c:705-736`；`core/0006 补丁:54-108` | 读 `/chosen` 属性：`osenvironment`（`:716`）、`ephemeral-storage`（`:721`）、`use-recovery-securityd`（`:729`）、`raphael-boot-version`、`raphael-kernel-sha256`（`core/0006`）；节点缺失/属性缺失都**安全 return/跳过**；无 panic；不访问硬件。**必须在 `PE_init_iokit()` 之前**（`startup.c:691` 的 SYSCTL 阶段在 `:708` 之前，`core/0006` 也注明该约束） |
| MIDDLE | `sysctl_load_brand_string` | `bsd/dev/arm64/sysctl.c:225-253` | 读 `/product` 节点 `product-soc-name`（`SecureDTLookupEntry` 失败直接 return；`zalloc_permanent(size, ZALIGN_NONE)` 仅分配属性长度）；无 panic/硬件 |
| MIDDLE | `sysctl_mib_startup` | `bsd/kern/kern_mib.c:1473-1497` | 读 `arm_debug_info()`/`ml_get_cpu_types()`/`ml_wait_max_cpus()`/`ml_cpu_cache_sharing()` 等 CPU 拓扑信息（来自前面 `ml_parse_cpu_topology`/`cpu_init` 内存结构）；若 `cputhreadtype != CPU_THREADTYPE_NONE` 注册 OID；无 panic；无 ADT |
| MIDDLE | `atboot_stackshot_entitlement` | `bsd/kern/stackshot.c:401-417` | 读两个 boot-arg（`SSHOT_ENTITLEMENT_BOOTARG_REPORT/FAIL`）；调 `thread_call_allocate_with_options`（`thread_call_zone` 已建，失败返回 NULL 不检查/不使用该分支）；无 hardware |
| MIDDLE | `entropy_analysis_sysctl_startup` | `bsd/crypto/entropy/entropy_sysctl.c:131-144` | 纯 sysctl OID 注册；无 ADT |
| MIDDLE | `hvg_sysctl_init` | `bsd/kern/hvg_sysctl.c:184-212` | 纯 sysctl OID 注册；无 ADT |
| MIDDLE | `sysctl_register_oid_early`（`SYSCTL_*` 宏家族，约 1727 条） | `bsd/sys/sysctl.h:407-443` | 纯 OID 链表注册；使用 `sysctl_oid_list`/锁初始化；无 ADT/硬件。**注意 OID 注册宏展开在编译期决定条目数，`core/0006` 新增的两个 `SYSCTL_PROC` 也各产生一条本段记录** |

#### EXCLAVES（16，0 条）

- 源码中仅有 `osfmk/kern/exclaves_boot.c:153` 的 `STARTUP(EXCLAVES, STARTUP_RANK_FIRST, exclaves_check_sk)`，但 RAPHAEL 不编译 exclaves（`config/Makefile` 跳过 `Private.Tightbeam.exports`，`core/0001 补丁:243-247`；`Tightbeam/exclaves not built`），CI 表 EXCLAVES=0。
- 注意 `STARTUP_SUB_EXCLAVES` 数值仍为 16；若未来开启 exclaves 需重新核对 `startup_phase` 与 `EXCLAVES` 回调依赖。

#### EARLY_BOOT（17，12 条实际编译）

| rank | 回调 | 源文件:行号 | 门控 / 依赖 / 风险 |
| --- | --- | --- | --- |
| FIRST | `procinit` | `bsd/kern/kern_proc.c:272-280` | 总是；`smr_hash_init`+`hashinit(maxproc/4)`/`hashinit(maxproc/16)`（`malloc` 来自 `M_PROC` kalloc）；无 ADT；若 `maxproc` 为 0/极小可在 `hashinit` 内异常（来自 `bsd_init` 之前的全局默认，通常 >0） |
| FIRST | `ulock_initialize` | `bsd/kern/sys_ulock.c:240-279` | 总是；按 `thread_max` 计算 `ull_hash_buckets`，`zalloc_permanent(sizeof(ull_bucket_t)*buckets, ZALIGN_PTR)`；`assert(ull_bucket != NULL)` 在 RELEASE 为 no-op 但 `zalloc_permanent` KMA_ZERO 假定非空，内存不足会返回 NULL 后续解引用；无 ADT |
| FIRST | `cleanup_csegbufsz_experiment` | `osfmk/vm/vm_compressor.c:798-808` | `#if (XNU_TARGET_OS_OSX && __arm64__)`（`:760`）；`PEReadNVRAMProperty("_csegbufsz_experiment",...)`（若 NVRAM 有该键才 `erase_csegbufsz_experiment_property_async()`，后者 `thread_call_allocate_with_priority` 并 `thread_call_enter`）；无 panic；依赖 PE NVRAM 接口（`PEReadNVRAMProperty` 在无 IONVRAM 时返回 FALSE/打印，不阻塞；但若读取实现内部等待 IONVRAM 需注意，见 `osfmk/kern/clock.c` 类似路径） |
| FIRST | `socd_client_set_primary_kernelcache_uuid` | `osfmk/kern/socd_client.c:89-97` | 总是；仅当 `socd_client_trace_available && kernelcache_uuid_valid` 才写 `PE_write_socd_client_buffer(...)`；否则直接返回；`socd_client_init` 在 PMAP_STEAL 阶段调 `PE_init_socd_client()`（无 SOCD 属性返回 0 长度即关闭）；无 panic |
| MIDDLE | `set_awl_scratch_exists_flag_and_subscribe_for_pm` | `osfmk/kern/debug.c:2309-2331` | 总是；读 ADT `/arm-io/wdt` 的 `awl-scratch-supported`（节点/属性缺失直接 return）；命中非零才置 `awl_scratch_reg_supported` 并 `cpu_event_register_callback`；**不访问硬件寄存器**（只登记回调） |
| MIDDLE | `telemetry_init`（`core_analytics` 事件队列） | `osfmk/kern/core_analytics.c:118-127` | `CONFIG_TELEMETRY=1`；`mpsc_daemon_queue_init_with_thread(..., "daemon.core-analytics-events", MPSC_DAEMON_INIT_NONE)` 启动内核线程/队列；**依赖 `PGZ`? 否**；若线程创建/队列失败，初始化函数返回值被忽略（`kern_return_t result` 未检查）→ 可能留下未初始化队列但不会立即 panic；无 ADT |
| MIDDLE | `exe_boothash_salt_generate` | `bsd/kern/kern_exec.c:6140-6148` | 总是；无 `exe_boothash_salt` boot-arg 时 `read_random(&exe_boothash_salt, ...)`；依赖 DRBG 已由 `early_random_init` 初始化（`arm_vm_init.c:1903` 之前已跑）；无 ADT |
| MIDDLE | `IOResolveCoreFilePath` | `iokit/bsddev/IOKitBSDInit.cpp:1195-1226` | `#if IOPOLLED_COREFILE`（文件内 `:1140`；当前构建 `IOPOLLED_COREFILE=1`）；读 ADT `/product` 的 `kernel-core-dump-location`（节点/属性缺失直接 return；`"preboot"`/`"default"` 才设置 `kdp_corefile_path`，其他值 `IOLog` 警告不改）；**不访问磁盘**；依赖 `PE_init_iokit` 已执行（本回调在 `startup.c:717`，晚了 `PE_init_iokit` 在 `:708`） |
| MIDDLE | `kmem_crypto_init` | `osfmk/vm/vm_kern.c:2777-2791` | 总是；`crypto_random_kmem_ctx_size()` + 对每个 kmem sizeclass 做 `zalloc_percpu_permanent(ctx_size)` 并 `crypto_random_kmem_init(ctx)`；依赖 corecrypto/DRBG；无 ADT；若 `ctx_size` 异常大或 `zalloc_percpu_permanent` 资源不足可能失败（`__zpercpu` 分配无 NULL 检查）；内存量 `KMEM_NUM_SIZECLASS * ctx_size * ncpu` |
| MIDDLE | `vm_deferred_reclamation_init` | `osfmk/vm/vm_reclaim.c:1491-1503` | `#if CONFIG_DEFERRED_RECLAIM`（文件按 `osfmk/conf/files:311 optional config_deferred_reclaim`；VM_BASE 含该项=1）；`os_log_create` + `kernel_thread_start_priority(reclaim_thread, ...)`；线程创建失败返回值被忽略（无 panic）；无 ADT；`os_log_create` 依赖 OSLOG 已完成（已在本回调之前的上一个 subsystem） |
| MIDDLE | `vm_pageout_create_gc_thread` | `osfmk/vm/vm_pageout.c:5112-5131` | 总是；`kernel_thread_create(vm_pageout_garbage_collect, ..., BASEPRI_DEFAULT, &thread)` 失败即 **`panic("vm_pageout_garbage_collect: create failed")`**（`:5118-5121`）；`thread->reserved_stack` 回填；无 ADT |
| MIDDLE（**未编译**） | `pgz_init` | `osfmk/kern/zalloc.c:5595-5652` | 被 `#if CONFIG_PROB_GZALLOC`（`zalloc.c:5167`）包住；RELEASE `pgzalloc` 不在 `VM_RELEASE`，不编译（CI EARLY_BOOT 计数 12 而不是 13 即此原因） |
| MIDDLE（**未编译**） | `iotrace_init`、`initialize_exclaves_ranges`、`initialize_exclaves_upcall_range` | `osfmk/kern/iotrace.c:85`、`osfmk/kern/exclaves.c:2575`、`osfmk/kern/exclaves_upcalls.c:593` | `CONFIG_IOTRACE=0`、`CONFIG_EXCLAVES=0` 裁掉 |
| LAST | `lockdown_mode_init` | `bsd/kern/lockdown_mode.c:43-83` | 非 x86 分支（arm64 取 `#else` `STARTUP(EARLY_BOOT, STARTUP_RANK_LAST, lockdown_mode_init)`，`:82-84`）；`PEReadNVRAMBooleanProperty(kLockdownModeNVRAMVariableKey, ...)` 失败只打印 `lockdown_mode: error getting state from nvram` 并保持 0，不 panic；成功后 `lockdown_mode_init_done=1` + `wakeup`；依赖 IOKit/NVRAM 读取接口，但失败可容忍 |
| LAST（**未编译**） | `lockdown_mode_init_async`、`kcov_init` | `bsd/kern/lockdown_mode.c:81`（x86-only）、`san/coverage/kcov.c:101`（`CONFIG_KCOV=0`） | 裁掉 |

#### LOCKDOWN（`~0u`，0 条）

- 没有任何 `STARTUP(LOCKDOWN, ...)` 注册。`osfmk/kern/startup.c:774` 的 `kernel_startup_initialize_upto(STARTUP_SUB_LOCKDOWN)` 的实际作用：在 `startup_phase == 17` 时把游标消费到 `cur->subsystem <= 0xffffffff`（理论只可能匹配 subsystem=`0xffffffff` 的条目，实际 0 条），然后设置 `startup_phase = 0xffffffff`；随后 `zalloc.c:9531/9616/9635/9703`、`kalloc.c:1465`、`smr.c:2308` 把 `startup_phase >= STARTUP_SUB_LOCKDOWN` 当作“已 lockdown/启动段结束”的布尔条件。这条调用本身不执行任何回调，但它把 `startup_phase` 推入特殊终态（观测上不要在它之后再调用 `kernel_startup_initialize_upto`，否则 `assert(startup_phase < upto)` 在 `:401` 失效或循环不再推进）。

### 1.3 依赖 ADT / boot-arg / 特殊页表状态汇总

- **依赖 ADT 节点的本段回调**：`sysctl_load_devicetree_entries`（`/chosen` 的 `osenvironment`/`ephemeral-storage`/`use-recovery-securityd` + `core/0006` 的 `raphael-boot-version`/`raphael-kernel-sha256`）、`sysctl_load_brand_string`（`/product/product-soc-name`）、`IOResolveCoreFilePath`（`/product/kernel-core-dump-location`）、`set_awl_scratch_exists_flag_and_subscribe_for_pm`（`/arm-io/wdt/awl-scratch-supported`）。**全部为缺失即安全跳过/返回**，不 panic。
- **依赖 `/defaults`（`PE_get_default`）**：`atm_init`（`startup.c:450` 在 OSLOG 之前；`kern.disable_atm`/`kern.atm_diagnostic_config`）、`sched_init`（`kern.sched_pri_decay_limit`）、`thread_group_init`（`kern.thread_group_extra_bytes`/`kern.perf_tg_no_dipi`/`kern.thread_group_set_by_bankvoucher`）、`dlil_init`（`kern.skywalk_netagent_enable`/`kern.skywalk_netagent_disable`，`bsd/net/dlil.c:2318-2325`）。`PE_get_default` 在 `/defaults` 缺失时回退 IOKit `IODTGetDefault`（`:546`），两者均无属性时返回 FALSE，调用方用默认值；无 panic。当前 `boot/adt/adtlib.py` 未注入任何 `/defaults` 属性；D22AP 模板存在 `/defaults` 节点（PRE-09 §2.2），缺失属性走默认。
- **依赖 boot-arg 的显著项**：`cs_init`（cs_* 5 项）、`waitq_bootstrap`（wqsize）、`sched_init`（sched_pri_decay_limit/sched_debug/direct_handoff）、`thread_group_init`（kern.thread_group_*）、`stackshot_init`（stackshot_maxsz）、`task_init`（task_* 与 PM 参数）、`turnstiles_init`/`coalitions_init`（hash 大小等）、`oslog_init_firehose`（firehose_*）、`oslog_init_log_queues`（lq_size_order/lq_nslots，`TUNABLES` 阶段读取）、`sysctl_mib_startup`、`EARLY_BOOT` 的 `exe_boothash_salt`/`lockdown_mode` NVRAM 键、以及 `startup.c:475-483`（`PE_i_can_has_debugger` 存在时查 `-show_pointers`/`-no_slto_panic`）。当前 profiles `bootargs=[]`（`boards/profiles/daily.toml:6` 等），这些均为默认值路径。
- **`stram`**：仅 `sleep_token_buffer_init`（`osfmk/arm64/cpu.c:1268-1290`）使用，`WITH_CLASSIC_S2R` 未定义（PRE-09 §0.2），本段不编译、不访问。
- **`consistent-debug`**：仅 `PE_consistent_debug_inherit`（`arm_init.c:576` → `pexpert/arm/pe_consistent_debug.c:81-88`）读取 `/chosen/consistent-debug-root`；它在 `arm_init` 阶段、早于 `arm_vm_init` 返回，**不属于本段 STARTUP / `kernel_bootstrap` 后段**。当前 D22AP 该属性为 0（PRE-09 §1.3/§2.2），早退。
- **特殊 pmap 状态**：本段 KMEM/ZALLOC 回调依赖 `vm_mem_bootstrap` 已完成 `kmem_init`/`vm_page_bootstrap` 并建立 physmap、内核段映射与 `kernel_pmap`；`io_map_init`（KMEM LAST）完成后 `ml_io_map` 走 `kmem_alloc` 分支（`osfmk/arm/io_map.c:101-131`），所以本段之后 `ml_io_map` 可用（前提是 `startup_phase >= KMEM`，本段满足）。`mapping_free_prime`（`startup.c:509`）依赖 pmap PV 空闲链表/页池；若 `!XNU_MONITOR` 走 `mapping_free_prime_internal()`（`osfmk/arm/pmap/pmap_ppl_interface.c:207-237`），循环 `pve_feed_page` 失败（`kr != KERN_SUCCESS`）会触发 `panic("%s: failed, no pages available? kr=%d")`（`:234-236`），是 pmap 后段第一个可能的内存/pv 页耗尽 panic 点。

---

## 2. `kernel_bootstrap`：`STARTUP_SUB_OSLOG` 后到 `load_context` 之间

依据 `osfmk/kern/startup.c:423-598`（行号为 pinned）：

| 行号 | 语句/函数 | 行为、内存/ADT/panic 风险 |
| --- | --- | --- |
| `:453` | `kernel_startup_initialize_upto(STARTUP_SUB_OSLOG);` | 执行 KTRACE/PERCPU/EVENT/CODESIGNING/OSLOG（详见 §1）；OSLOG 期间 `startup_phase=11`，返回后 `12` |
| `:455-458` | `#if CONFIG_UBSAN_MINIMAL ubsan_minimal_init();` | 当前 RELEASE 未启用（`CONFIG_UBSAN_MINIMAL` 未在 RAPHAEL MASTER options 中） |
| `:460-463` | `#ifdef CONFIG_BTI_TELEMETRY bti_telemetry_init();` | `CONFIG_BTI_TELEMETRY` 由 `SECURITY_RELEASE` 含 `config_bti_telemetry` 启用。函数（`osfmk/arm64/bti_telemetry.c:426-438`）打印、`SPLAY_INIT`、`lck_mtx_init`，并 `thread_call_allocate_with_options(...)`；若返回 NULL 则 **`panic("Failed to allocate drain callout!")`**（`:435-437`）；依赖 `thread_call_zone`（ZALLOC 已建）但不依赖 THREAD_CALL 子系统；无 ADT/硬件 |
| `:465-468` | `#if KASAN kasan_late_init();` | KASAN 未启用，不编译/不执行 |
| `:470-473` | `#if CONFIG_TELEMETRY telemetry_init();` | `osfmk/kern/telemetry.c:260-305`：`kmem_alloc(kernel_map, &telemetry_buffer.buffer, telemetry_buffer.size, KMA_DATA|KMA_ZERO|KMA_PERMANENT)`，默认 `TELEMETRY_DEFAULT_BUFFER_SIZE = 16*1024`（`:126`，可由 boot-arg `telemetry_buffer_size` 覆盖，上限 `TELEMETRY_MAX_BUFFER_SIZE` `:270-272`）；失败打印并返回；再解析 `telemetry_notification_leeway`/`telemetry_sample_rate`；`thread_call_allocate_with_options` 后 `assert(telemetry_ca_send_callout != NULL)` 在 RELEASE 为 no-op；无 ADT；分配 16 KiB 属小内存 |
| `:475-483` | `PE_i_can_has_debugger(NULL)` + `-show_pointers`/`-no_slto_panic` | 仅 boot-arg；无 ADT/硬件 |
| `:486` | `console_init()`（`osfmk/console/serial_console.c:193-213`） | 首次调用（`console_ring.len==0`）：`kmem_alloc(kernel_map, &console_ring.buffer, KERN_CONSOLE_RING_SIZE + ptoa(2), KMA_NOFAIL|KMA_PERMANENT|KMA_KOBJECT|guard...)`；`KERN_CONSOLE_RING_SIZE = vm_map_round_page(256 * (MAX_CPUS+1), PAGE_SIZE-1)`（`:105-108`），`MAX_CPUS=8` 时 `256*9=2304` 四舍五入到 1 页（RAPHAEL 按 `__ARM_16K_PG__` 使用 16 KiB 页，`core/0001`/PRE-09 §0.2），加 2 guard page 约 48 KiB；初始化 `console_ring` 指针/长度和三个锁（`flush_lock`/`write_lock`）；**不重画屏、不碰显示 MMIO/ADT**；`KMA_NOFAIL` 内存不足风险低但存在。`console_init` 可重入（后续再次调用直接 return） |
| `:489` | `stackshot_init()`（`osfmk/kern/kern_stackshot.c:1100-1111`） | `clock_timebase_info`、按 `max_mem` 算 `max_tracebuf_size`、解析 `stackshot_maxsz` boot-arg；无分配/无硬件 |
| `:492` | `sched_init()`（`osfmk/kern/sched_prim.c:563-605`） | 读 boot-arg `sched_pri_decay_limit`/`sched_debug`/`direct_handoff`，查 `PE_get_default("kern.sched_pri_decay_limit")`（`/defaults` 缺失安全）；`SCHED(sched_name)` 打印；`expecting_ipi_wfe_timeout_usec` 时间转换；`SCHED(init)/rt_init/pset_init/processor_init` 等纯内存调度结构初始化；无 ADT 硬件访问/panic（除内部断言关闭） |
| `:496` | `mac_policy_init()`（`#if CONFIG_MACF`；`security/mac_base.c:334-352`） | `mac_policy_list` 清零/初始化；`XNU_TARGET_OS_OSX=1` 分支 `kalloc_type(struct mac_policy_list_element, MAC_POLICY_LIST_CHUNKSIZE, Z_WAITOK|Z_ZERO)`（`:346-348`，注意 `XNU_TARGET_OS_OSX` 因跨平台用 `#if !XNU_TARGET_OS_OSX` 选 static 表，否则 kalloc；`MAC_POLICY_LIST_CHUNKSIZE` 常量为几十条目，属小内存）；无 ADT/硬件 |
| `:499` | `kernel_startup_initialize_upto(STARTUP_SUB_MACH_IPC);` | 执行 MACH_IPC（42 条，§1）；`ipc_init` 的 `kmem_suballoc` 依赖 KMEM 范围已建立 |
| `:506` | `PMAP_ACTIVATE_KERNEL(master_cpu);` | **arm64 上为空宏**：`osfmk/vm/pmap.h:509-516` 在没有 `PMAP_ACTIVATE` 定义时展开为 `(void)`；全树 grep `#define PMAP_ACTIVATE` 只有此文件的 fallback；arm64 实际内核映射在 `arm_vm_init`/`pmap_bootstrap` 已建立 `TTBR1`/`cpu_tte`，本处不调用任何 pmap 函数/不访问页表/不读 ADT |
| `:509` | `mapping_free_prime();`（`osfmk/arm/pmap/pmap_ppl_interface.c:207-237`） | `XNU_MONITOR=0` → `mapping_free_prime_internal()`（`osfmk/arm/pmap/pmap_data.c:2154-2177`）：循环补充 `pv_free_array` 到 `pv_alloc_initial_target` 与 `pv_kern_free` 到 `pv_kern_alloc_initial_target`，每次 `pve_feed_page(0)`；若页/资源不足 `kr != KERN_SUCCESS` → **`panic("%s: failed, no pages available? kr=%d")`**（`:234-236`）；是 `pmap_startup` 后第一个 pmap 内存资源 panic 风险点 |
| `:512` | `machine_init();`（`osfmk/arm/machine_routines_common.c:1452-1461`） | `debug_log_init()`（`osfmk/kern/debug.c:506-520`）：`if (!gPanicBase) { printf("debug_log_init: Error!! gPanicBase is still not initialized\n"); return; }`（当前 ADT 无 `/chosen/embedded-panic-log-size`，`gPanicBase=0`，安全返回）；`clock_config()`（`osfmk/kern/clock.c:356-366` → `clock_oldconfig()` `osfmk/kern/clock_oldops.c:190-213` 初始化 alarm 锁/timer_call/clock_list 配置 + `ntp_init`）；`ml_lockdown_init()`（`osfmk/arm64/machine_routines.c:1507-1512`，无 KTRR/CTRR 时为空）；`pmap_map_globals()` 仅在 `debug_enabled`（debug boot-arg）时执行，当前为 0；无 ADT 读取/硬件读写 |
| `:515` | `thread_machine_init_template();`（`osfmk/kern/thread.c:399-403`） | 设置 `thread_template` 的 machine 模板（`machine_thread_template_init`）；纯内存；无 ADT |
| `:518` | `clock_init();`（`osfmk/kern/clock.c:368-377` → `clock_oldinit()` `clock_oldops.c:216-230`） | 遍历 `clock_list` 调 `c_init`；无真实硬件时钟对象时为空循环；纯内存/锁 |
| `:525` | `thread_group_init();`（`#if CONFIG_THREAD_GROUPS`；`osfmk/kern/thread_group.c:98-151`） | **读 `/defaults` 属性 3 个**（`kern.thread_group_extra_bytes`、`kern.perf_tg_no_dipi`、`kern.thread_group_set_by_bankvoucher`，默认 8/0/1）；`zone_create("thread_groups", tg_size, ...)`；创建 system/background/VM/io storage/perf_controller 5 个 thread group（`:130-142`）；`PE_get_default` 失败/缺失安全用默认；无硬件 |
| `:530` | `coalitions_init();`（`#if CONFIG_COALITIONS`；`osfmk/kern/coalition.c:2300-2342`） | `smr_hash_init`、`init_task_ledgers()`、`init_coalition_ledgers()`；校验并创建各 coalition 类型的 init/corpse coalition；若 `coalition_create_internal` 返回非 `KERN_SUCCESS` → **`panic`**（`:2327-2330,2335-2338`），类型表不合法 `panic`（`:2320-2321`）；纯内存/zone 分配 |
| `:534` | `code_signing_init();` | `CODE_SIGNING_MONITOR=0` → 编译 `bsd/kern/code_signing/xnu.c:43-60` 的 `#if !CODE_SIGNING_MONITOR` 分支：仅 `lck_mtx_init(&compilation_service_lock, &xnu_codesigning_lck_grp, 0)`；不读 ADT、不调用 AMFI/TXM/PPL、不分配大内存、无 panic |
| `:535` | `code_signing_configuration(NULL, &cs_config);`（`bsd/kern/kern_codesigning.c:123-...`） | 首次执行（`cs_config_set` false）：在内存中置 `CS_CONFIG_MAP_JIT | DEVELOPER_MODE_SUPPORTED | COMPILATION_SERVICE | LOCAL_SIGNING | OOP_JIT`（`:147-151`）；`#if CODE_SIGNING_MONITOR` 不成立跳过 csm 查询；`#if DEVELOPMENT||DEBUG` 不成立跳过全部 boot-arg/amfi_mask 解析（`:217-317`）；最终 `cs_config_set=true`、写 `cs_monitor=CS_MONITOR_TYPE_NONE`（`:390-400`）。不读 ADT、不读 AMFI、不碰硬件；`cs_config` 局部变量仅被 `#if XNU_TARGET_OS_OSX && (DEVELOPMENT||DEBUG)`（`:536-540`）使用，RELEASE 下不使用 |
| `:543` | `task_init();`（`osfmk/kern/task.c:1026-...`） | 解析多组 task_* boot-arg（`task_exc_guard_default` 仅 DEV；`hwm_user_cores` `#if CONFIG_COREDUMP`；`task_wakeups_monitor_*`、`task_iomon_*`、`io_telemetry_limit`）、`proc_init_cpumon_params()`、`#if CONFIG_COALITIONS` 断言 `task_ledger_template` 由 coalitions 创建（RELEASE assert 消失）；`task_ref_init()`、`task_zone_init()`，`zalloc_flags(proc_task_zone, ...)` 分配 `kernproc` 和 `kernel_task` / `task_ro`（见 `task.c:1138+`）；纯内存/zone；无 ADT/硬件 |
| `:546` | `thread_init();`（`osfmk/kern/thread.c:405-415`） | `machine_thread_init()`（arm64 `osfmk/arm64/pcb.c:658` 初始化线程上下文/PC 模板，纯软件）+ `init_thread_ledgers()`（ledger zone）；无 ADT/硬件 |
| `:549` | `restartable_init();`（`osfmk/kern/restartable.c:524-530`） | 初始化 `rr_hash` 队列头；纯内存 |
| `:552` | `workq_init();`（`bsd/pthread/pthread_workqueue.c:5275-5286`） | 时间间隔转换（`clock_interval_to_absolutetime_interval`，依赖 timebase 已初始化）+ `thread_deallocate_daemon_register_queue(&workq_deallocate_queue, ...)`；纯内存/队列 |
| `:555` | `turnstiles_init();`（`osfmk/kern/turnstile.c:766-778`） | `ctsid_nonce = early_random() & mask`、`turnstiles_hashtable_init()`；纯内存；`early_random()` 依赖 DRBG 已初始化 |
| `:559` | `page_worker_init();`（`#if PAGE_SLEEP_WITH_INHERITOR`；`osfmk/vm/vm_options.h:49` =1） | 初始化页睡眠 worker（内存/锁/队列）；无 ADT/硬件 |
| `:563` | `mach_init_activity_id();` | activity id 初始化（纯内存/atomic） |
| `:566` | `host_statistics_init();`（`osfmk/kern/host.c:622-625`） | `nanoseconds_to_absolutetime(HOST_STATISTICS_TIME_WINDOW*NSEC_PER_SEC, ...)`；纯计算，依赖 timebase 常量 |
| `:570` | `exception_init();`（`osfmk/kern/exception.c:149-162`） | 解析 boot-arg `-panic_on_exception_triage`；DEV 打印；无 ADT/硬件 |
| `:574` | `sfi_init();`（`#if CONFIG_SCHED_SFI`；`osfmk/kern/sfi.c:227-253`） | 初始化 `sfi_lock`、`timer_call_setup(&sfi_timer_call_entry, ...)`、遍历 `MAX_SFI_CLASS_ID` 为已注册 class 分配 `thread_call_allocate_with_options` 并 `waitq_init`；未注册的类除 `SFI_CLASS_UNSPECIFIED` 外触发 **`panic("Gap in registered SFI classes")`**（`:246-251`）；依赖此前 `sfi_early_init`（由 scheduler 早期调用）已填充类表；无 ADT/硬件 |
| `:582` | `kernel_thread_create((thread_continue_t)kernel_bootstrap_thread, NULL, MAXPRI_KERNEL, &thread);` | 创建 `kernel_bootstrap_thread`；需要 `thread_init`/`task_init`/scheduler 基础已就绪；会分配线程结构、kernel stack（`stack_alloc` 从内核 map 分配栈页）；失败（`result != KERN_SUCCESS`）→ **`panic("kernel_bootstrap: result = %08X")`**（`:584-586`）；无 ADT；后续 `thread->state=TH_RUN`、`mach_absolute_time()`、`thread_set_thread_name`、`thread_deallocate` |
| `:596` | `load_context(thread);`（`startup.c:925-1000`） | `machine_set_current_thread`（汇编 `cswitch.s`）、`PMAP_ACTIVATE_KERNEL`（空宏）、检查 `thread->kernel_stack` 否则 `stack_alloc_try` 失败 **`panic("load_context")`**（`:950-952`）、调度器计数/processor 状态更新、`smr_cpu_join`、`PMAP_ACTIVATE_USER`、`machine_load_context(thread)`；不读 ADT；无硬件 MMIO |

**本节重点风险排序**：`mapping_free_prime`（pv 页耗尽 panic）> `kernel_thread_create`/`load_context`（线程/栈分配失败 panic）> OSLOG `oslog_init_firehose`（`KMA_NOFAIL` 大 alloc）与 `oslog_init_log_queues`（per-CPU 槽内存，存在 `thread_call_allocate` 但依赖 zone）> `coalitions_init`/`sfi_init` 条件 panic > `bti_telemetry_init` 分配 panic。`code_signing_init`/`code_signing_configuration` 在 RAPHAEL 下没有 monitor 依赖，安全。

---

## 3. AMFI / 信任缓存 / lockdown 链（重点排雷）

### 3.1 代码签名监控环境与 `CODESIGNING` 回调/配置

- 宏推导：`CONFIG_SPTM=0`、`XNU_MONITOR=0` ⇒ `PMAP_CS_PPL_MONITOR=0`（`osfmk/vm/pmap_cs.h:70-76`）；`bsd/sys/code_signing_internal.h:43-58` 因此走 `#else`：`CODE_SIGNING_MONITOR=0`，`CODE_SIGNING_MONITOR_PREFIX=xnu`。
- 实际编译路径：`bsd/conf/files:426-428` 同时编译 `code_signing/txm.c`、`ppl.c`、`xnu.c` 三个文件，但：
  - `bsd/kern/code_signing/txm.c:632-665` 的 `code_signing_init` 在 `#if CONFIG_SPTM` 里（查看文件开头/上下文确认包裹；无 CONFIG_SPTM 时不生效）；
  - `bsd/kern/code_signing/ppl.c:43-780` 整个实现被 `#if PMAP_CS_PPL_MONITOR` 包住（`:43`），RAPHAEL 只得到空翻译单元；
  - `bsd/kern/code_signing/xnu.c:43-60` 的 `#if !CODE_SIGNING_MONITOR` 分支生效：`code_signing_init()` 只做 `lck_mtx_init(&compilation_service_lock, &xnu_codesigning_lck_grp, 0)`。
- `CODESIGNING` 子系统唯一条目是 `STARTUP(CODESIGNING, STARTUP_RANK_FIRST, cs_init)`（`bsd/kern/kern_cs.c:190`）；`cs_init` 仅解析 5 个 `cs_*` boot-arg（`:165-188`），不依赖 ADT/AMFI，无 panic。
- `code_signing_configuration()`（`bsd/kern/kern_codesigning.c:123-414`）在 `CODE_SIGNING_MONITOR=0`、`DEVELOPMENT||DEBUG=0` 下只设置内存里的 5 个 `CS_CONFIG_*` 标志并写 `cs_config_set=true`/`cs_monitor=CS_MONITOR_TYPE_NONE`；不读 `/chosen`、不读 `amfi`，无 panic。`#if CODE_SIGNING_MONITOR` 的 `csm_enabled()`/TXM 访问和 `#if DEVELOPMENT||DEBUG` 的 `amfi` boot-arg 解析全被裁掉。
- 结论：**在该阶段不会因为缺少 AMFI/TrustCache 属性而 panic；真正的 panic 在后面的 `trust_cache_runtime_init()`。**

### 3.2 `trust_cache_runtime_init` / `load_static_trust_cache`

来源文件：`bsd/conf/files:424` 恒编译 `bsd/kern/kern_trustcache.c`。文件按 `#if CONFIG_SPTM`（`:50`）/ `#elif PMAP_CS_PPL_MONITOR`（`:274`）/ `#else`（`:438`）三分；RAPHAEL 走 `#else`（`osfmk/kern/startup.c:766-772` 先调 `trust_cache_runtime_init()` 再调 `load_static_trust_cache()`）。

#### 3.2.1 **硬阻断结论：`trust_cache_runtime_init()` 在当前 RAPHAEL 内核必然 panic**

`bsd/kern/kern_trustcache.c:457-498`（`#else` 分支）：

```c
void trust_cache_runtime_init(void) {                      /* :458 */
    bool allow_second_static_cache = false;
    bool allow_engineering_caches = false;
    bool allow_legacy_caches = false;
    ...
    if (img4if == NULL) {                                  /* :477 */
        panic("image4 interface not available");           /* :478 */
    }
    if (amfi == NULL) {                                    /* :482 */
        panic("amfi interface not available");             /* :483 */
    } else if (amfi->TrustCache.version < 2) {             /* :484 */
        panic("amfi interface is stale: %u", ...);         /* :485 */
    }
    trustCacheInitializeRuntime(trust_cache_rt, trust_cache_mut_rt,
        allow_second_static_cache, allow_engineering_caches,
        allow_legacy_caches, IMG4_RUNTIME_DEFAULT);        /* :488-494 */
    lck_rw_init(&trust_cache_rt_lock, &trust_cache_lck_grp, 0); /* :497 */
}
```

- `img4if` 定义：`libkern/img4/interface.c:5-19`，初始 `NULL`，只由 `img4_interface_register()` 赋值（且重复注册 panic）。
- `amfi` 定义：`libkern/amfi/amfi.c:5-15`，初始 `NULL`，只由 `amfi_interface_register()` 赋值（重复注册 panic）。
- **全 pinned 树与全本仓 grep**：`amfi_interface_register` / `img4_interface_register` 只有定义与头文件声明（`libkern/libkern/amfi/amfi.h:270-282`、`libkern/libkern/img4/interface.h:399-414`），没有任何 XNU 源码调用；本仓 `kernel/`、`drivers/`、`boot/` 也无调用或外部模块注册。Apple 的真实系统由预链的 `AppleMobileFileIntegrity.kext`/`AppleImage4` 等注册它们；RAPHAEL 无 KDK 强制加载、无这些 kext（`core/0001` 头注释“无 KDK force-load”，`config/Makefile` 过滤 Private exports）。
- 因此按 pinned 当前代码，执行流在 `osfmk/kern/startup.c:769` **必定**进入 `kern_trustcache.c:478` 的 `panic("image4 interface not available")`；它发生在 `OSKextRemoveKextBootstrap()`（`startup.c:783`）、`machine_lockdown()`（`:794`）、`PE_lockdown_iokit()`（`:807`）、`bsd_init()`（`:824`）**之前**。CI `kernel.macho` 字符串表同时包含 `"image4 interface not available"` 和 `"amfi interface not available"`，证实该 `#else` 分支已编译。
- 这是跨过 `pmap_startup` 后的**首要确定性卡点**（比 `bsd_init` 的 `IOKitInitializeTime` 更早）。后续若要到达 `bsd_init`/USB hook，必须在 `startup_phase < EARLY_BOOT`（实际在 `trust_cache_runtime_init` 之前）解决：
  1. 由外部模块/内核补丁注册 `img4_interface_register()` 与 `amfi_interface_register()` 的可用实现（含 `amfi->TrustCache.version >= 2` 及 `TrustCache.load/id/query/...` 回调；`SECURITY_READ_ONLY_LATE` 要求必须在 `machine_lockdown()` 之前注册）；或
  2. 在 pinned XNU 上做最小适配补丁（例如在无 monitor/无 AMFI 环境跳过或返回安全失败）——但这是新的行为改动，需单变量任务与真机证据，不能以空桩静默成功（遵守仓库“不挂空桩”原则）。本卡只预研，不实施。
- 另注意：`trust_cache_runtime_init` 的 `trustCacheInitializeRuntime(...)` 是 restored `EXTERNAL_HEADERS/TrustCache/API.h` 中的 `static inline`（由 dxb `patches/TrustCache.patch` 从历史 tag 恢复），不依赖外部库符号；即使跳过两个 NULL 检查，`lck_rw_init` 也只在内存初始化，不读 ADT。

#### 3.2.2 `load_static_trust_cache()` 的 panic/返回矩阵（若 `trust_cache_runtime_init` 被解决）

`bsd/kern/kern_trustcache.c:1023-1159`：

| 条件 | 行为 |
| --- | --- |
| `trust_cache_rt == NULL`（本分支为 `&trust_cache_rt_storage` 非空） | `:1036-1038` return（`trust_cache_static_init=true` 已置） |
| `amfi->TrustCache.version < 1` | `:1040-1044` 打印 `unable to load static trust cache: interface not supported` 后 return，不 panic |
| `SecureDTLookupEntry(NULL, "chosen/memory-map", &memory_map) != kSuccess` | `:1046-1050` 打印 `unable to find chosen/memory-map in the device tree: %d` 后 return，**不 panic** |
| `SecureDTGetProperty(memory_map, "TrustCache", &tc_range, &tc_dt_prop_length)` 失败（无该属性） | `tc_offsets` 保持 NULL、`tc_segment_length=0`；继续到 `:1064` 分支 |
| `TrustCache` 属性存在但 `length != sizeof(DTTrustCacheRange)`（16 字节） | `:1054-1057` **panic** `unexpected size for TrustCache property` |
| `tc_segment_length == 0` 且 `tc_offsets != NULL && tc_offsets->num_caches != 0` | `:1065-1067` **panic** `trust cache segment is zero length but trust caches are available` |
| `tc_segment_length == 0`（无 `TrustCache` 属性/长度 0） | `:1070-1071` 打印 `no external trust caches found (segment length is zero)` 后 return，**不 panic** |
| `tc_segment_length != 0` 且 `tc_offsets->num_caches == 0` | `:1072-1074` **panic** `trust cache segment isn't zero but no trust caches available` |
| `num_caches` 乘法/加法溢出、segment 长度不足、offset 越界等 | `:1079-1103` 各类 **panic** |
| 首个 module（`i==0`，static）`amfi->TrustCache.loadModule` 返回非 `kTCReturnSuccess` | `:1139-1145` **panic** `failed to load static trust cache module`；engineering module（`i>0` 且 `trust_cache_rt->allowEngineeringTC`）失败只打印并 `continue`，不 panic（`:1123-1126` 若不允许则跳过） |

**ADT 属性名与取值**
- `chosen/memory-map`（`SecureDTLookupEntry(NULL, "chosen/memory-map", ...)`）
- `TrustCache`（`DTTrustCacheRange { vm_offset_t paddr; size_t length; }`，`bsd/sys/trust_caches.h:56-59`；要求 16 字节）
- 同节点的 AuxKC 属性（`osfmk/arm64/arm_vm_init.c:1363-1374` 在更早的 `arm_vm_prot_init` 读取）：`AuxKC`、`AuxKC-mach_header`（`DTMemoryMapRange` 16 字节）
- `OSKext` loader info 同节点属性（`iokit/Kernel/IODeviceTreeSupport.cpp:319-357` 的 `IODTGetLoaderInfo`）：`Kernel-__HEADER`、`Kernel-__SYMTAB`、`Kernel-__KLD`、`Kernel-__KLDDATA`、`Kernel-__LINKEDIT`
- `arm_vm_prot_init` 先于本卡已运行（PRE-07 已在真机跨过 `b2(5)`）：同一 `chosen/memory-map` 的 `TrustCache` 也在 `arm_vm_init.c:1309-1344` 读取；`TrustCache` 大小错误/位置高于 `segLOWEST` 在 RELEASE 会 panic（`:1320,1339`），`AuxKC` 布局错误 panic（`:1387`）。这说明当前真机 ADT 即使存在 `memory-map`，也**没有**触发这些 panic（PRE-07 的 b2(5) 已点亮）；但 `load_static_trust_cache()` 在 `kern_trustcache.c:1046` 用相同路径查同一节点，且缺失安全返回。
- 本仓 `boot/adt/adtlib.py` / `boot/integrate.py` 注入情况表：

| 属性/节点 | 本仓是否注入 | 代码依据 |
| --- | --- | --- |
| `/chosen/raphael-usb-mac`、`/chosen/raphael-usb-peer-mac`（6 字节二进制，需显式 `--usb-mac-from-lock`） | 条件注入（可选） | `boot/adt/adtlib.py:655-707`、`boot/adt/adt.py:128-132`；PRE-08 §3.2 |
| `/chosen/raphael-boot-version`、`/chosen/raphael-kernel-sha256` | 打包时总是注入（`boot/integrate.py:342-371`） | `boot/integrate.py:358-363`；配合 `core/0006` 的 sysctl |
| `/chosen/random-seed`（64 字节） | 打包时注入（`integrate.py:365-371`） | `boot/integrate.py:67,366-371`；满足 `PE_get_random_seed`（PRE-07 已记录） |
| `/chosen/memory-map` 节点及 `TrustCache` 属性 | **不注入** | `boot/adt/adtlib.py` 全文无 `memory-map`/`TrustCache`；`boot/integrate.py` 无 `TrustCache`；来自 D22AP 基础 ADT 模板（若模板本身没有则无） |
| `/chosen/memory-map/AuxKC`、`AuxKC-mach_header`、`Kernel-__*` | **不注入** | 同上；OSKext loader info 返回 -1 路径安全 |
| `/chosen/osenvironment`、`ephemeral-storage`、`use-recovery-securityd` | **不注入** | `sysctl_load_devicetree_entries` 缺失即跳过（安全） |
| `/defaults` 节点本身 | 模板自带（PRE-09 §2.2 实测 D22AP `/defaults` 存在；具体属性不注入） | `PE_get_default` 查 `/defaults` 失败则回退 IOKit；无属性返回默认 |
| `/product/product-soc-name` | 不修改（模板原有/缺失均可） | `sysctl_load_brand_string` 缺失直接 return |
| `/arm-io/wdt/awl-scratch-supported` | 不注入 | `set_awl...` 缺失直接 return |

#### 3.2.3 静态 trust cache 在镜像中的位置与当前 `kernel.macho` 核对

- 在 RAPHAEL 的非 SPTM/非 PPL `#else` 分支，**静态 trust cache 不是 Mach-O 的某个段/section 内容**：XNU 通过 `chosen/memory-map/TrustCache` 获得 bootloader（iBoot）放在物理内存中的整段 blob；`load_static_trust_cache` 把 `tc_range->paddr` 经 `phystokv` 映射后按 `trust_cache_offsets_t` 解析：`uint32_t num_caches; uint32_t offsets[0];`（`bsd/sys/trust_caches.h:61-68`），第一个 offset 指向的 module 被标记为 **`kTCTypeStatic`**（`kern_trustcache.c:1109-1112`），第二个（若 `CONFIG_SECOND_STATIC_TRUST_CACHE` 且 `trust_cache_rt->allowSecondStaticTC`）为第二静态；其余为 `kTCTypeEngineering`（仅 `allowEngineeringTC` 时加载，`:1122-1126`）。因此它既不在 `__TEXT.__const`、也不在 `__DATA_CONST.__trust`/`__LINKEDIT`；`__LINKEDIT`/`__PRELINK__` 是 kext/符号用途，与 trust cache 无直接关系。
- `arm_vm_init.c:1309-1344` 同样把 `TrustCache` 作为 `segEXTRADATA` 的一部分映射（若属性存在），进一步证实它是 DT memory-map 区域而非 Mach-O 段。
- 本机 CI `kernel.macho` 核对：`llvm-objdump -h` / 段表全部段为 `__TEXT`、`__DATA_CONST`、`__TEXT_EXEC`、`__KLD`、`__LASTDATA_CONST`、`__LAST`、`__KLDDATA`、`__DATA`、`__BOOTDATA`、`__PRELINK_TEXT`、`__PRELINK_INFO`、`__PLK_TEXT_EXEC`、`__PLK_DATA_CONST`、`__PLK_LLVM_COV`、`__PLK_LINKEDIT`、`__LINKINFO`、`__CTF`、`__LINKEDIT`；**不存在任何名称含 `trust` 的段/section**（模型测试不依赖该二进制；该结论仅作旁证记录在证据目录）。因此当前构建没有编入静态 trust cache；在没有 iBoot `TrustCache` 属性的裸机 ADT 上，`load_static_trust_cache` 走 `no external trust caches found` 返回路径（前提是先解决 `trust_cache_runtime_init` 的 AMFI/img4 NULL panic）。

### 3.3 `OSKextRemoveKextBootstrap`

- 调用链：`osfmk/kern/startup.c:782-783` → `libkern/OSKextLib.cpp:434-438` → `OSKext::removeKextBootstrap()`（`libkern/c++/OSKext.cpp:1156-1395`）。
- 当前 KC 格式：`PE_get_primary_kc_format()`（`pexpert/gen/kcformat.c:189-211`）在 `PE_get_kc_header(KCKindPrimary)` 为空/非 `MH_FILESET` 时检查 `static_kernelcache`（`osfmk/arm/arm_init.c:285`：`&__thread_starts_sect_end[0] != &__thread_starts_sect_start[0]`）。CI `kernel.macho` 中 `__thread_starts` section size 为 **0**（section 表 idx4 size `0x00000000`），故 `static_kernelcache=false`，返回 **`KCFormatKCGEN`**（`kcformat.c:199-204`）。
- `VM_MAPPED_KEXTS` 在 arm64 定义为 0（`OSKext.cpp:171-180` 的 `#elif __arm__ || __arm64__`），因此进入 `#else // !VM_MAPPED_KEXTS` 分支（`:1365-1390`）：
  - 调 `IODTGetLoaderInfo("Kernel-__HEADER"/"Kernel-__SYMTAB"/"Kernel-__KLD"/"Kernel-__KLDDATA"/"Kernel-__LINKEDIT",...)`：内部 `IORegistryEntry::fromPath("/chosen/memory-map", gIODTPlane)`，节点不存在返回 -1（`:328-331`）；存在但属性缺失/长度!=16 也返回 -1（`:333-341`）。所有调用点对 -1 都有 `if (0 == ...)` / `if (dt_result == 0 && ...)` 保护或跳过，不 panic。
  - `seg_kld = getsegbyname("__KLD")`、`seg_klddata = getsegbyname("__KLDDATA")`（`:1213-1214`）；无 KTRR/CTRR（`:1223` 条件成立）时若 IODT 没给 loader 信息但段存在且 `vmaddr/vmsize` 非零，则调 `ml_static_mfree(ml_static_ptovirt(seg_kld->vmaddr - gVirtBase + gPhysBase), seg_kld->vmsize)`（`:1231-1235`）和类似 `__KLDDATA`（`:1241-1253`）。CI `kernel.macho` 实况：`__KLD` segment vmsize=`0x4000`（内含 `__KLD,__text` size=`0x11fc`），`__KLDDATA` segment vmsize=`0x4000`（含 `__const`/`__cstring`/`__mod_init_func`/`__mod_term_func`/`__bss`），`__PRELINK_TEXT`/`__PRELINK_INFO`/`__PLK_DATA_CONST`/`__PLK_TEXT_EXEC`/`__PLK_LINKEDIT`/`__PLK_LLVM_COV` 均 size=0，无 `__PRELINK,__symtab` section。
  - `kc_format != KCFormatFileset` 且 `!sKeepSymbols`：尝试 `IODTGetLoaderInfo("Kernel-__LINKEDIT")`；裸机 ADT 无 `chosen/memory-map` 时返回 -1，跳过释放 `__LINKEDIT`（不会 panic）；`keepsyms` boot-arg 存在时才 `sKeepSymbols`，当前无。
  - 返回 `kOSReturnSuccess`（`:1392-1394`）。
- **对“直接链接的外部模块”的影响**：本仓外部模块对象通过 `kernel/patches/xnu-11215.81.4/link/0001-add-external-module-object-link-hook.patch` 的 `EXTERNAL_MODULE_OBJECTS` 追加到链接 list（`makedefs/MakeInc.kernel` hunk），其代码/数据落在常规 `__TEXT_EXEC`/`__DATA`/`__BSS` 等段（按函数/变量属性），**不在 `__KLD`/`__KLDDATA`/`__BOOTDATA`**；因此 `OSKextRemoveKextBootstrap` 释放 `__KLD`/`__KLDDATA` 以及 `machine_lockdown` 释放 `__BOOTDATA` 不会移除我们的直接链接代码/数据。**约束（后续实现需遵守）**：外部模块源码不得把代码/持久数据放入 `__KLD`/`__KLDDATA`/`__BOOTDATA`/`__startup_data` 等启动段；也不得在 `machine_lockdown` 后写 `__DATA_CONST`（见 3.4）。
- 注：本步骤的 `OSKextLog("Jettisoning kext bootstrap segments.")` 调用发生在 `PE_init_iokit()` 之后（`startup.c:708` 早于 `:783`），`OSKext::initialize()` 已在 `InitIOKit()` 中完成（`iokit/Kernel/IOStartIOKit.cpp:131-168,144` 调 `OSlibkernInit()`；`OSKext::initialize()` 在 `:103`），日志路径不依赖 MMIO。

### 3.4 `machine_lockdown`

- 调用链：`osfmk/kern/startup.c:793-794` → `osfmk/arm64/machine_routines.c:547-636`。
- 宏条件：`CONFIG_SPTM=0`、`KERNEL_INTEGRITY_WT` 未定义（`MONITOR` 未定义）、`KERNEL_INTEGRITY_KTRR`/`KERNEL_INTEGRITY_CTRR` 均未定义、`XNU_MONITOR=0`。因此执行路径：
  1. `arm_vm_prot_finalize(PE_state.bootArgs)`（`:561` → `osfmk/arm64/arm_vm_init.c:1648-1754`）：
     - `ml_static_mfree(phystokv(gPhysBase), segLOWEST - gVirtBase)`（`:1667` 释放内核段之前的低物理内存到 VM）；
     - `if (!segSizePLKDATACONST && !segSizePLKTEXTEXEC && segSizePRELINKTEXT)`（`:1673`）：本镜像 `__PRELINK_TEXT` size=0，条件不成立，跳过 `:1675`；
     - `arm_vm_page_granular_RNX(segPRELINKTEXTB, 0, ...)`、`(segPLKDATACONSTB, 0, ...)`（`:1679-1680` 空范围 no-op）；
     - `cpu_stack_alloc(&BootCpuData)` + `arm64_replace_bootstack(&BootCpuData)`（`:1682-1683` 分配并切换启动栈到新栈）；
     - `ml_static_mfree(phystokv(segBOOTDATAB - gVirtBase + gPhysBase), segSizeBOOTDATA)`（`:1684` **释放整个 `__BOOTDATA` 段**，其中含 `__init_entry_set`（STARTUP 表）、`__init`、`__data`）；
     - `#if __ARM_KERNEL_PROTECT__`（`:1686-1688`）：RAPHAEL 未定义该宏（`RAPHAEL.h`/`board_config.h` 无，构建无 `-D`），不执行 `arm_vm_populate_kernel_el0_mappings()`；
     - `#if XNU_MONITOR`（`:1690-1725`）：不执行 `pt_entry_t` 清零/删除 KLD/LINKEDIT 静态映射；
     - `#if defined(KERNEL_INTEGRITY_KTRR) || defined(KERNEL_INTEGRITY_CTRR)`（`:1727-1748`）：不执行 `arm_vm_page_granular_RNX(__LAST/__KLD...)`；
     - **无条件执行** `arm_vm_page_granular_RNX(segDATACONSTB, segSizeDATACONST, ARM64_GRANULE_ALLOW_BLOCK)`（`:1750`）：把内核 `__DATA_CONST` 段收紧为只读+NX（block 粒度），然后 `__builtin_arm_dsb(DSB_ISH)` + `flush_mmu_tlb()`（`:1752-1753`）。
  2. `CONFIG_KERNEL_INTEGRITY` 内 `KERNEL_INTEGRITY_WT` 分支不编译，`monitor_call(MONITOR_LOCKDOWN)` 不执行（`MONITOR` 未定义）。
  3. `XNU_MONITOR` 的 `pmap_lockdown_ppl()` 不执行（`:608-610`）；`invalidate_hmac_function` 为 NULL（从未 `set_invalidate_hmac_function`）跳过（`:629-633`）；置 `lockdown_done = 1`（`:635`）。
- **对 `ml_io_map` 映射的 framebuffer Device 写的影响**：`ml_io_map` 创建的映射是 pmap 中针对具体物理地址的 leaf/block 映射（`pmap_map_bd`/kmem 路径，`iols` `osfmk/arm/io_map.c:88-133`），**不属于内核 Mach-O 的任何段范围**；`arm_vm_prot_finalize` 只对 `segDATACONSTB` 等段范围调用 `arm_vm_page_granular_RNX`，且没有 PPL/KTRR/CTRR 全局页表封锁或 `pmap_lockdown_ppl`。因此 **在 `machine_lockdown()` 之后，`ml_io_map` 建立的 framebuffer（以及 `glue` 的 USB PHY/GCC MMIO）Device 映射仍然有效且可写（Device-nGnRnE/WIMG_IO 属性不变）**。但必须遵守：
  - 外部模块不要将**可写**变量放在 `__DATA_CONST`（链接后会被 `:1750` 设为只读；只读 const 数据放这里没问题）；
  - 不要使用 `__startup_data`/`__startup_const` 来保存 lockdown 后仍需要的状态（`__BOOTDATA` 在 `:1684` 被释放给 VM）——当前外部模块的 `raphael_post_step` 缓冲/变量必须是常规 `__DATA`/`__BSS`；
  - `__ARM_KERNEL_PROTECT__` 未启用，所以不会切换到 EL0 专用缩减 TCR/页表；framebuffer 映射在 kernel VA 下无需额外 UNMAP/REMAP；
  - `machine_lockdown` 之后 `startup_phase == 0xffffffff`，`zalloc`/`kalloc` 进入 lockdown 后语义（`zalloc.c:9531,9616,9635`、`kalloc.c:1465`），之后不应再依赖启动期 zone 的 `ZC_NOENCRYPT` 等特殊路径。

### 3.5 `PE_lockdown_iokit`（补充）

- `osfmk/kern/startup.c:806-807`（`#ifdef IOKIT`）→ `pexpert/arm/pe_init.c:384-401`：先 `zalloc_iokit_lockdown()`（`osfmk/kern/zalloc.c:10573-10576`，唯一动作 `zone_share_always = false`），再 `StartIOKitMatching()`（`iokit/Kernel/IOStartIOKit.cpp:178-197`）：`gRootNub->startIOServiceMatching()` 返回 FALSE 时 **`panic("Failed to start IOService matching")`**（`:182-185`）；成功后 `#if !NO_KEXTD` 若 `OSKext::iokitDaemonAvailable()`（无 kextd/用户态尚未启动，应为 false）则 `adjustBusy(1)`。当前内核无外部 kext personality，`gRootNub` 已在 `PE_init_iokit`→`InitIOKit`（`iokit/Kernel/IOStartIOKit.cpp:131-168`）创建并 attach；此处主要风险是 `startIOServiceMatching()` 因缺 platform expert 匹配/内部依赖失败而 panic，需下轮观测。

---

## 4. `kernel_bootstrap_thread` → `bsd_init` → `net_init_run()` 精确时序与 16 个观测锚点

### 4.1 `kernel_bootstrap_thread` 精确语句顺序（`osfmk/kern/startup.c:610-850`）

| 行号 | 语句 | 备注/风险 |
| --- | --- | --- |
| `:623` | `idle_thread_create(processor, idle_thread);` | `osfmk/kern/sched_prim.c:6954-6984`；`kernel_thread_create` 失败 **`panic("idle_thread_create failed: %d")`**（`:6963-6966`）；分配 idle 线程栈 |
| `:632` | `sched_startup();` | `sched_prim.c:6994-7022`；启动 `sched_init_thread`，失败 **`panic("sched_startup")`**（`:7001-7005`）；`thread_block(THREAD_CONTINUE_NULL)` 进行一次调度切换（依赖 scheduler 能切回；不需要定时器中断） |
| `:638` | `thread_daemon_init();` | 线程回收守护（`osfmk/kern/thread.c`） |
| `:643` | `kernel_startup_initialize_upto(STARTUP_SUB_THREAD_CALL);` | 执行 THREAD_CALL 6 条（`thread_call_initialize` 创建 daemon 线程、`__smr_cpu_init_thread` 等）；`thread_call_initialize` 失败 panic |
| `:650-651` | `suspend_cluster_powerdown(); thread_bind(processor);` | 绑定当前处理器；纯软件 |
| `:657` | `mapping_adjust();` | arm64 实现（`osfmk/arm/machine_routines_common.c` 或 `vm_kern`；调整 pmap 临时映射）；依赖 vm/pmap 已就绪 |
| `:663` | `clock_service_create();` | `osfmk/kern/clock_oldops.c:236-247`：对 `clock_list` 调 `ipc_clock_init`；纯软件/端口创建 |
| `:668` | `device_service_create();` | `osfmk/device/device_init.c:90+`：创建 device service；纯软件 |
| `:670` | `phys_carveout_init();` | `osfmk/kern/debug.c:545-597`：若 `!PE_i_can_has_debugger(NULL)` 直接 return；否则按 `phys_carveout_mb` boot-arg 做 `kmem_alloc_contig`（当前无 debug boot-arg/无 carveout，低风险） |
| `:674` | `kdp_init();`（`#if MACH_KDP`） | `osfmk/kdp/kdp_udp.c:2225-2314`（`CONFIG_KDP_INTERACTIVE_DEBUGGING` 分支）或空桩 `:2318-2320`；`debug_log_init()` 已安全打印错误；`kdp_timer_callout_init()` 等纯软件/锁；当前 RELEASE `CONFIG_KDP_INTERACTIVE_DEBUGGING` 需配置（未启用时为空函数） |
| `:678` | `alternate_debugger_init();`（`#if ALTERNATE_DEBUGGER`） | 当前未编译（CI 二进制无 `########## ALTERNATE_DEBUGGER` 字符串） |
| `:683` | `hv_support_init();`（`#if HYPERVISOR`） | 未定义，不编译 |
| `:688` | `bootprofile_init();`（`#if CONFIG_TELEMETRY`） | `osfmk/kern/telemetry.c:1619-1670`：仅当 `bootprofile_type`/`bootprofile_buffer_size`/`bootprofile_interval_ms` 三个 boot-arg 全部给出时才 `kmem_alloc`；默认 `bootprofile_type=kBootProfileDisabled`，直接 return（`:1664-1665`）；低风险 |
| `:691` | `kernel_startup_initialize_upto(STARTUP_SUB_SYSCTL);` | 执行 SYSCTL 1735 条（含 `sysctl_load_devicetree_entries` 读取 `/chosen` 5 属性与 `sysctl_load_brand_string` 读取 `/product`） |
| `:700-704` | `vm_kernel_addrperm/buf_kernel_addrperm/vm_kernel_addrperm_ext/vm_kernel_addrhash_salt/salt_ext = early_random()` | 纯 DRBG |
| `:708` | `PE_init_iokit();`（`#ifdef IOKIT`） | `iokit/Kernel/IOStartIOKit.cpp:131-168`：`IOLibInit`/`InitIOKit`（`OSlibkernInit`、`IOLibInit`、`IOCatalogue`/`IOService` 初始化、`gRootNub` 创建 attach）；失败内部多处 `panic`（如 `Failed to initialize IOKit root nub` `:158`）；无 ADT 新读取（`PE_state.deviceTreeHead` 已在早前设置），但会建立 IOKit registry 树 |
| `:711` | `assert(ml_get_interrupts_enabled() == FALSE);` | `MACH_ASSERT=0` 下为空语句；实际 DAIF 仍屏蔽 |
| `:717` | `kernel_startup_initialize_upto(STARTUP_SUB_EARLY_BOOT);` | 执行 EARLY_BOOT 12 条（见 §1.2）；此时仍关闭中断（DAIF 屏蔽） |
| `:723` | `(void) spllo();` | `osfmk/kern/spl.h:39` → `ml_set_interrupts_enabled(TRUE)`（`osfmk/arm/machine_routines_common.c:1020-1077`）：先检查 DAIF 全屏蔽，再 `DAIFClr` 清 `DAIFSC_STANDARD_DISABLE = FIQF|IRQF|ASYNCF`（`osfmk/arm64/proc_reg.h:486`）；**从这里起 FIQ/IRQ 可投递** |
| `:728` | `initialize_screen(NULL, kPEAcquireScreen);` | `osfmk/console/video_console.c:2797-2972`；`boot_vinfo==NULL` 跳过 `:2804-2931` 整个映射/vinfo 更新块；switch `kPEAcquireScreen` 首先检查 `if (gc_acquired) break;`（`:2944-2946`）。而 `arm_init` 的 `PE_create_console()`（`pexpert/arm/pe_init.c:537-550`）在 `PE_state.video.v_display==0`（`boot_args` 本身被 `boot/darwin/src/darwin_xnu.c` 清零，`PE_state.video` 全 0）走 `PE_initialize_console(&PE_state.video, kPETextMode)`（`:548`）→ `initialize_screen(&PE_state.video,...)` 进入 `if (boot_vinfo)` 块，因 `v_baseAddr=0` 命中 `:2854-2860` 的 "No video" 分支，置 `v_depth=0`、`gc_acquired = TRUE`（`:2860`）。因此 `startup.c:728` 的 `kPEAcquireScreen` 在启动时不重画、不清屏、不新映射；但若未来 `gc_acquired` 被改回 FALSE 或传入非 NULL `boot_vinfo`，该分支会走 `vc_progress_set`/`gc_enable` 等并可能覆盖屏幕内容（见锚点分组说明） |
| `:733` | `vm_commpage_init();` | 建立 commpage（`osfmk/arm/commpage/commpage.c`），映射共享页、初始化 commpage 数据（含 `commpage_update_atm_diagnostic_config` 等）；依赖 vm/pmap 与 `commpage_text` 预留映射（`arm_vm_init` 的 `commpage_text_kva`）；若映射/分配失败可能有 panic（`commpage.c` 内部） |
| `:734` | `vm_commpage_text_init();` | 初始化 commpage 文本代码映射（arm64 固定 commpage 代码）；无 ADT |
| `:738` | `mac_policy_initmach();`（`#if CONFIG_MACF`） | `security/mac_base.c:364-378`：若 `load_security_extensions_function` 非空调用（`OSlibkernInit` 后可能非空？见 `libkern/c++/OSRuntime.cpp:137+` 注册；若空则跳过）；置 `mac_late=1`；不 panic |
| `:741` | `vnguard_policy_init();`（`#if CONFIG_VNGUARD`） | `CONFIG_VNGUARD=0`（仅 `BSD_DEV/DEBUG`；`core/0001 补丁:140-141`），不编译 |
| `:747-748` | `dtrace_early_init(); sdt_early_init();`（`#if CONFIG_DTRACE`） | DTrace 早期初始化（`bsd/dev/dtrace/dtrace.c` 等）；纯软件/内存；DTrace 状态依赖 `PE_parse_boot_argn`（无硬件 MMIO） |
| `:751-764` | `#if CODE_SIGNING_MONITOR` 的 `csm_check_lockdown_mode()`/`csm_initialize_provisioning_profiles()` | `CODE_SIGNING_MONITOR=0`，不编译 |
| `:766-769` | `kernel_bootstrap_log("trust_cache_init"); trust_cache_runtime_init();` | **RAPHAEL 必 panic("image4 interface not available")**（`bsd/kern/kern_trustcache.c:477-479`），除非先注册 `img4if`/`amfi` 接口；详见 §3.2 |
| `:772` | `load_static_trust_cache();` | 若上一关通过：`chosen/memory-map` 缺失/无 `TrustCache` 安全打印返回；属性存在则按 §3.2.2 校验/加载 |
| `:774` | `kernel_startup_initialize_upto(STARTUP_SUB_LOCKDOWN);` | 无 LOCKDOWN 注册条目；把 `startup_phase` 设为 `0xffffffff` |
| `:783` | `OSKextRemoveKextBootstrap();` | 释放 `__KLD`/`__KLDDATA`（见 §3.3）；当前返回成功 |
| `:789` | `mbuf_tag_init();`（`#if SOCKETS`） | 初始化 mbuf tag 表（锁/zone/哈希，纯内存）；依赖 SOCKETS 编译与 `zone`；无 ADT |
| `:794` | `machine_lockdown();` | 见 §3.4；释放 `__BOOTDATA`、收紧 `__DATA_CONST`，无 PPL/KTRR；framebuffer io 映射不受影响 |
| `:807` | `PE_lockdown_iokit();`（`#ifdef IOKIT`） | 见 §3.5；`zalloc_iokit_lockdown` + `StartIOKitMatching`（失败 panic） |
| `:813` | `vm_set_restrictions(machine_info.max_cpus);` | `osfmk/vm/vm_pageout.c:5024-5057`：解析 `vm_restricted_to_single_processor` boot-arg；否则按 `num_cpus<=3` 设 `vm_restricted_to_single_processor`（`machine_info.max_cpus` 来自 `ml_get_topology_info`，8 核时 `max_cpus=8` -> FALSE）；无 ADT/硬件 |
| `:817` | `kperf_init_early();`（`#if KPERF`） | kperf 早期初始化（`osfmk/kperf/`；纯内存/计数器配置，不读 ADT；若缺 `CPU_COUNTERS` 可能为部分空实现；无 panic 预期） |
| `:824` | `bsd_init();`（`#ifdef MACH_BSD`） | 进入 BSD 初始化，见 §4.3 |

### 4.2 `spllo()` 后中断风险（GIC 未初始化 + `fiq_context_init` 已开虚拟定时器）

交叉核对 PRE-04 结论与源码：

1. **`fiq_context_init(TRUE)` 已早于 `spllo` 打开虚拟定时器**：`osfmk/arm/arm_init.c:658` → `osfmk/arm64/machine_routines.c:2584-2589`：`assert(ml_get_interrupts_enabled() == FALSE)`（RELEASE 无操作）后 `_enable_virtual_timer()`（`:2571-2581`）写 `CNTV_CTL_EL0 = CNTV_CTL_EL0_ENABLE`（`ENABLE=1<<0`，`IMASK` 位未置 1，即未屏蔽定时器中断输出），写 `CNTP_CTL_EL0 = CNTP_CTL_EL0_IMASKED` 屏蔽物理定时器。`fiq_context_init` 不返回错误也无 panic，`arm_init` 继续到 `machine_startup(args)` → `kernel_bootstrap()`。因此到 `startup.c:723` 执行 `spllo()` 时，**CPU 侧 CNTV 定时器已处于 enabled 且可能 `ISTATUS=1`（TVAL 复位/初值）状态**。
2. **GIC 完全未初始化**：`HAS_GIC_V3` 未定义 ⇒ `pe_init_fiq()` 为空（`pexpert/arm/pe_fiq.c:173-176`；`PE_init_cpu` 在 `pexpert/arm/hwtrace/hwtrace.c:469-478` 调用它）；没有任何代码写 `GICD_CTLR`、`GICR_WAKER/IGROUPR0/ISENABLER0`、`ICC_SRE_EL1/PMR/BPR/IGRPEN0/IGRPEN1`。按 ARM GICv3 复位态：distributor disable、所有中断 disabled、Group0 未使能，且 SM8150 的 virtual timer PPI 为 INTID 19（PRE-04 §2.2），未使能/未路由；因此**正常硬件复位状态下 `spllo()` 后不会收到来自 GIC 的 IRQ/FIQ**（定时器 PPI 在 GICR 被 ISENABLER=0 挡住，且 CPU interface 未使能 Group）。这是“能过 `spllo()`”的预期路径，但它是**依赖 GIC 复位/引导器未遗留配置的隐式前提**，本卡未读取真机 GICD_CTLR/GICR_ISENABLER0 验证。
3. **一旦有 IRQ 进来（例如 bootloader/ATF 遗留使能或后续某步误开 SPI/Group1）**：`locore.s` 的 `fleh_irq`（`osfmk/arm64/locore.s:1290-1297`）→ `sleh_irq`（`osfmk/arm64/sleh.c:2346-2376`）。`USE_APPLEARMSMP` 未定义，`#if USE_APPLEARMSMP` 为假，直接执行 `cdp->interrupt_handler(cdp->interrupt_target, cdp->interrupt_refCon, cdp->interrupt_nub, cdp->interrupt_source)`（`:2361-2364`）；`cdp->interrupt_handler` 只有 `ml_install_interrupt_handler`（`osfmk/arm64/machine_routines.c:944-964`）会设置，RAPHAEL 路径尚未注册任何 handler ⇒ **空函数指针调用（跳转 0 或进入非法地址）**。此外该分支无 `ICC_IAR1_EL1` ACK/`ICC_EOIR1_EL1` EOI（只有非 Apple 通用路径不做 EOI），电平中断会反复触发。
4. **一旦有 FIQ 进来**：`fleh_fiq`（`osfmk/arm64/locore.s:1319-1328`）→ `sleh_fiq`（`osfmk/arm64/sleh.c:2379-2479`）：
   - `ml_get_timer_pending()`（`:2406`）读 `CNTV_CTL_EL0.ISTATUS`；若 CNTV 到期则 `type=DBG_INTR_TYPE_TIMER`；
   - `#if HAS_IPI` 未定义，跳过 IPI 分支；`#if APPLEVIRTUALPLATFORM` 未定义（RAPHAEL 未定义），不读 `ICC_IAR0_EL1`（`:2420-2422` 不编译），不写 `ICC_EOIR0_EL1`（`:2466-2471` 不编译）；
   - 进入 `else` 通用块（`:2446-2464`）：无条件 `cdp->cpu_decrementer = -1; rtclock_intr(TRUE);`（`:2454-2462`）；因为从未 ACK/EOI GIC，且虚拟定时器 level 仍 asserted，返回后 `fleh_fiq` 的异常返回会再次触发，形成 **FIQ 自旋/中断风暴**（即使 `rtclock_intr` 重装 `CNTV_TVAL`，期间 GIC 状态/未确认活动优先级仍可能重复触发；且若 FIQ 源不是 timer，`ml_get_timer_pending()` 为假仍落到同一块调用 `rtclock_intr`，不会清理外设中断）。
   - 另有 `fleh_fiq_generic` 为 `PANIC_UNIMPLEMENTED`（`locore.s:1309-1315`），未使用。
5. **结论**：`spllo()` 打开的是 DAIF 标准屏蔽位（IRQ/FIQ/SError），在当前 GIC 未配置前提下预期“无中断进来”从而能继续到 `initialize_screen`；但这与 SM8150 硬件实际/eFuse/ATF 遗留 GIC 状态强相关，**是下一轮真机观测的高优先级检查**（建议在 `spllo` 前读 `GICD_CTLR`/`GICR_ISENABLER0`/`CNTV_CTL_EL0`，或在 `code 10`→`code 11` 间用硬件看门狗/色带确认未挂死；长期修复按 PRE-04 §3.2 的最小 GICv3+timer 驱动方案在 `pe_init_fiq`/`sleh_fiq` 挂真实 ACK/EOI）。本卡未改代码，不在此落任何中断适配。

### 4.3 `bsd_init()` 内部精确顺序到 `net_init_run()`（`bsd/kern/bsd_init.c:482+`，叠加本仓补丁插入点）

> 本表行号为 pinned 源码；`core/0002` 在 `:699 vfsinit()` 之后插入 `raphael_hfs_register()` 检查（补丁行 `:100-110`）；`core/0003` 在 `:878 inittodr(0)` 之后把根挂载循环改为 `raphael_kernel_mount_root()`（补丁 `:297-325`）；`core/0004` 在 `:874 net_init_run()` 之后、`:878 inittodr(0)` 之前插入 `raphael_kernel_usb_start()`/`raphael_kernel_usb_stage()`（补丁 `:63-71`）。

| 顺序 | pinned 行 | 语句 | 备注/风险 |
| --- | --- | --- | --- |
| 1 | `:506` | `throttle_init();` | I/O throttle 初始化；纯内存/锁 |
| 2 | `:508` | `printf(copyright);` | `CONFIG_DEBP` 路径；`printf` 走 kprintf/console，`console_init` 已做，安全 |
| 3 | `:512` | `dev_kmem_init();`（`#if CONFIG_DEV_KMEM`） | 仅当 `CONFIG_DEV_KMEM` 编译（当前 MASTER options 不在 RAPHAEL 列表，淘汰/空） |
| 4 | `:517` | `kauth_init();` | 初始化 kauth 子系统锁/cred zone（纯内存） |
| 5 | `:520-571` | `set_bsdtask_info(kernel_task, kernproc);`、`proc_ro_alloc(...)`、`process_name`、`lck_mtx_init`×3、`fdt_init(kernproc)`、`execargs_cache = zalloc_permanent(bsd_simul_execs*sizeof(vm_offset_t), ...)`、`ut = current_uthread()` | `proc_ro_alloc`/`zalloc_permanent` 分配小内存；`assert(bsd_simul_execs != 0)` 在 RELEASE 消失；无 ADT |
| 6 | `:578` | `mac_policy_initbsd();`（`#if CONFIG_MACF`） | `security/mac_base.c:384-408`：`printf("MAC Framework successfully initialized")`；遍历 `mac_policy_list` 调已加载 policy 的 `mpo_policy_initbsd`（当前无第三方 kext/MAC policy，空）；不读 ADT/无 panic |
| 7 | `:597-669` | `session_alloc(kernproc)`、`pgrp_alloc(0, ...)`、`pghash_insert_locked`、`LIST_INSERT_HEAD(allproc...)`、`proc_set_task(kernproc, kernel_task)`、`mac_cred_label_associate_kernel`、`proc_update_creds_onproc`、`chgproccnt(0,1)`、`kmem_suballoc(kernel_map, &bsd_pageable_range..., bsd_pageable_map_size, ..., KMS_PERMANENT|KMS_NOFAIL, VM_KERN_MEMORY_BSD)` | `kmem_suballoc` 使用 `KMS_NOFAIL`（失败可能 panic）；`bsd_pageable_map_size` 来自启动参数（`bsd_init.c` 全局默认）；分配 submap 元数据；无 ADT/硬件 |
| 8 | `:689` | `bsd_bufferinit();` (`bsd/dev/unix_startup.c:229-253`) | `bsd_startupearly()`（初始化 buffer 相关锁/zone）；`#if CONFIG_MBUF_MCACHE` 下 `mb_map = kmem_suballoc(kernel_map, &mb_range.min_address, nmbclusters*MCLBYTES, ..., KMS_NOFAIL,...)`；`bufinit()`（`bsd/vfs/vfs_bio.c:2181-2236`）：`hashinit(nbuf_hashelements, M_CACHE, ...)`、初始化 `buf_headers`、`cluster_init()`、`bcleanbuf_thread_init()` 启动线程，最后 `vm_set_buffer_cleanup_callout(buffer_cache_gc)` 返回非 `KERN_SUCCESS`（重复注册）会 **`panic("Couldn't register buffer cache callout for vm pressure!")`**（`:2233-2235`）；当前首次调用应成功，但 `kmem_suballoc` KMS_NOFAIL 在新 VA 范围耗尽/页表无法分配时可能 panic |
| 9 | `:695` | `IOKitInitializeTime();` (`iokit/Kernel/IOStartIOKit.cpp:72-88`) | **高风险挂起点**：设 `mach_timespec_t t = {30,0}`，调 `IOService::waitForService(IOService::resourceMatching("IORTC"), &t)`；`waitForService`（`iokit/Kernel/IOService.cpp:6669-6692`）→ `waitForMatchingService`（`:6554-6660`）：先 `copyExistingServices(matching, kIOServiceMatchedState, kIONotifyOnce)`；若无匹配服务则 `setNotification` 后按 `timeoutNS = 30 * kSecondScale` 转 `AbsoluteTime deadline`，`SLEEPNOTIFYTO(&result, deadline)`（`:6631-6635`，宏 `:316-317` = `IORecursiveLockSleepDeadline(gNotificationLock, event, deadline, THREAD_UNINT)`）。RAPHAEL 没有 IORTC driver/service（无 AppleRTC kext、ADT 无 IORTC 节点）；因此该线程会**睡眠等待 30 s 超时**。关键：deadline 唤醒依赖内核定时器中断（`rtclock_intr`/`assert_wait_deadline` 的 timer callout 唤醒）；当前 GIC 未配置（见 §4.2），定时器中断不投递，`thread_block` 后**无法被超时唤醒 ⇒ 永久死锁**（如果未来 GIC 定时器修好，则变成 30 s 阻塞，仍可能触发 30 s 硬件看门狗自动复位——见 PRE-08/STATUS 记载的 30s 看门狗现象）。随后 `clock_initialize_calendar()`（`osfmk/kern/clock.c:1031+`）：`PEGetUTCTimeOfDay`（`iokit/Kernel/IOPlatformExpert.cpp:1394-1405` → `IOPlatformExpert::getGMTTimeOfDay` `:394-397` 返回 0，无 IORTC 访问）、`clock_get_system_microtime`、`#if ENABLE_LEGACY_CLOCK_CODE`（`clock.c:97` 定义=1）调 `kernel_sysctlbyname("kern.monotonicclock_usecs",...)` 失败打印 `os_log`（`kern.monotonicclock_usecs` 依赖 CPU monotonic 时钟；`CPU_COUNTERS_BASE` 空，可能不存在）后 `has_monotonic_clock=0`；无不自杀 panic |
| 10 | `:699` | `vfsinit();` (`bsd/vfs/vfs_init.c:311-...`) | `vntblinit`（vnodes hash）、`vfs_event_init`、`nchinit`、`vfs_op_init/vfs_opv_init`；遍历静态 `vfsconf` 对每个文件系统调 `vfs_init`（如 devfs/fdesc/fifo 等）；`vfs_sysctl` 存在时 `kalloc_type(sysctl_oid)`；`vnode_authorize_init`、dead_mount 初始化；无 ADT；若静态 `vfsconf` 列表异常/`vfs_init` 失败/分配失败可能 panic |
| 11 | `core/0002` 插入（pinned `:699` 后） | `if (raphael_hfs_register() != 0) panic("raphael: failed to register built-in HFS+");` | `raphael_hfs_register()`（`core/0002` 新增 `bsd/raphael_hfs/raphael_hfs_builtin.c:175-205`）：若 `hfs_handle` 已存在返回 0；`hfs_converterinit()`（字符集转换表初始化）、构造 `vfs_fsentry`（`hfs_vfsops`、3 个 vnodeop desc、flags `VFS_TBLNOTYPENUM|VFS_TBLLOCALVOL|...|VFS_TBLCANMOUNTROOT|...`）、`vfs_fsadd(&vfe, &hfs_handle)` 失败返回错误；成功 `hfs_init_zones()`、`hfs_sysctl_register()`、打印 `raphael: built-in HFS+ ... registered`。若返回非 0 即 **panic**；`hfs_sysctl_register` 依赖 SYSCTL 子系统已在 `startup.c:691` 完成（OK）；`hfs_init_zones` 依赖 zalloc（OK）；`vfs_fsadd` 失败可能来自 vfs 表满/重复注册/内存不足 |
| 12 | `:704` | `proc_uuid_policy_init();`（`#if CONFIG_PROC_UUID_POLICY`） | 纯内存/sysctl；`PROC_UUID_POLICY` 若启用（常见）初始化 UUID policy 表；无 ADT |
| 13 | `:710` | `mcache_init();`（`#if CONFIG_MBUF_MCACHE`） | per-CPU mbuf cache 初始化；纯内存/zone |
| 14 | `:715` | `mbinit();` (`bsd/kern/uipc_mbuf.c:2209+`) | `read_random()` 初始化 mbuf redzone/obscure cookie；`VERIFY(nmbclusters != 0 && !(nmbclusters & 1))`（`:2315`，RELEASE 仍通过 `assfail` 生效）；`mbuf_table_init()`；`#if CONFIG_MBUF_MCACHE` 计算 `maxslabgrp`，`zalloc_permanent(slabstbl, ...)`（`:2333`）、`mcl_paddr`、检查 `m_total(MC_BIGCL)`/`m_minlimit` 等 `VERIFY`（`:2386-2408`）；`kernel_thread_start(mbuf_worker_thread_init, ...)`（`:2433`）；配置 `high_sb_max`/`sb_max` 等；`mbuf_dump_buf = zalloc_permanent(MBUF_DUMP_BUF_SIZE, ...)`（`:2518`）；依赖内存大小/`nmbclusters` 计算与 zalloc；无 ADT |
| 15 | `:716` | `restricted_in_port_init();` | SOCKETS 相关端口限制；纯内存 |
| 16 | `:725` | `audit_init();`（`#if CONFIG_AUDIT`） | security event auditing 初始化（锁/队列/可能 sysctl）；纯内存；无 ADT |
| 17 | `:730` | `knote_init();` | kqueue knote zone/初始化；纯内存 |
| 18 | `:734` | `eventhandler_init();` | eventhandler 列表锁/链表初始化；纯内存 |
| 19 | `:738` | `aio_init();` | async I/O 初始化；纯内存/锁 |
| 20 | `:740` | `pthread_init();` | POSIX thread 子系统初始化；纯内存/zone |
| 21-22 | `:743, :745` | `pshm_cache_init(); psem_cache_init();` | POSIX shm/sem 缓存/zone；纯内存 |
| 23 | `:753` | `nwk_wq_init();`（`#if NETWORKING`） | `bsd/net/nwk_wq.c:51-61`：`kernel_thread_start(nwk_wq_thread_func, NULL, &nwk_wq_thread)` 失败即 **`panic_plain("%s: couldn't create network work queue thread")`**（`:55-58`）；线程循环 `msleep0` 等待队列（当前无工作）；无 ADT |
| 24 | `:755` | `dlil_init();`（`#if NETWORKING`） | `bsd/net/dlil.c:2171-...`：大量 `CASSERT` 编译期；解析 `net_affinity`/`net_rxpoll`/`net_rtref`/`net_async`/`ifnet_debug` boot-arg（`:2292-2301`）；`VERIFY(dlil_pending_thread_cnt == 0)`（`:2303`）；`#if SKYWALK` 查 `PE_get_default("kern.skywalk_netagent_enable"/"_disable")`（`:2318-2325`）并 `VERIFY` 两者互斥（`:2332-2335`）；初始化 dlil 锁/zone/worker 线程（`dlil_init` 后段）；无 ADT 硬件；若自定义 boot-arg 冲突或 thread 创建失败可能 VERIFY/panic |
| 25 | `:759` | `socketinit();`（`#if SOCKETS`） | `bsd/kern/uipc_socket.c:396-443`：解析 `socket_debug`/`sosend_assert_panic` boot-arg；`so_cache_zone = zone_create("socache zone", ...)`（`:434-435`）；`in_pcbinit()`；`if (socketinit_done)` 防重入；纯内存/zone |
| 26 | `:761` | `domaininit();` (`bsd/kern/uipc_domain.c:720-757`) | `eventhandler_lists_ctxt_init`；`attach_domain` 依次挂 inet/inet6/mp/system/local/key/ndrv/vsock/routedomain；`init_domain` 对每个 domain 调 `dom_init`：`in_dinit`（`bsd/netinet/in_proto.c:286-325`）注册所有 inetsw 协议并 `proto_register_input(PF_INET, ...)`，**失败即 `panic("%s: failed to register PF_INET protocol: %d")`**（`:318-322`）；`route_dinit`（`bsd/net/rtsock.c:2491+`）注册 routesw；其他协议栈 initializer 可能调用 `thread_call_allocate`/`zalloc`/`mbuf` 分配；若 `VERIFY`（如 `inetdomain==NULL`、dom_flags）失败或注册表已存在会 panic |
| 27 | `:762` | `iptap_init();` | IPv4 tap 初始化（若编译）；纯软件 |
| 28 | `:769` | `(void) skywalk_init();`（`#if SKYWALK`） | 返回值被忽略；初始化 skywalk 子系统（网络栈）；纯软件/内存 |
| 29 | `:774` | `necp_init();`（`#if NETWORKING && NECP`） | NECP（网络扩展控制策略）初始化；纯软件/内存 |
| 30 | `:776` | `netagent_init();` | netagent 子系统初始化；纯软件/内存 |
| 31 | `:785` | `memorystatus_freeze_init();`（`#if CONFIG_FREEZE`） | 内存状态冻结初始化；纯内存/线程/调用 |
| 32 | `:791` | `memorystatus_init();`（`#if CONFIG_MEMORYSTATUS`） | jetsam/memorystatus 初始化；纯内存/锁/调用；无 ADT |
| 33 | `:800` | `sysctl_mib_init();` (`bsd/kern/kern_mib.c:1432+`) | 设置 `cpu64bit`/`watchpoint_flag`/`breakpoint_flag`/`cacheconfig`/`packages` 等 hw.* 数据（arm64 使用 `arm_debug_info()`、`ml_cpu_cache_sharing` 等 CPU 拓扑内存值）；注册 `sysctl_register_oid` 等；无 ADT/硬件 |
| 34 | `:803` | `bsd_autoconf();` (`bsd/kern/bsd_init.c:1103-1121`) | `kminit()`（`bsd/dev/arm/km.c:52-57`：`ttymalloc()` 分配 km tty）；依次执行 `pseudo_inits` 表中的 `ps_func`（由配置生成的伪设备 init，如 pty/specfs 等；当前无额外驱动）；返回 `IOKitBSDInit()`（`iokit/bsddev/IOKitBSDInit.cpp:117-126`：`IOService::publishResource("IOBSD")`，`#if IOPOLLED_COREFILE` 分配 `corefile_open_call` thread call），**返回值被 `bsd_init` 忽略**；`kminit`/pseudo init 中若有分配失败/锁/VERIFY 可能失败，当前无 ADT 读取 |
| 35 | `:806` | `dtrace_postinit();`（`#if CONFIG_DTRACE`） | DTrace 后初始化；纯软件 |
| 36 | `:817` | `loopattach();`（`#if NLOOP>0`） | `bsd/net/if_loop.c:637+`：创建/配置 `lo0` 回环 ifnet、挂 dlil family；纯软件/内存；无 ADT |
| 37 | `:821` | `gif_init();`（`#if NGIF`） | gif 隧道接口初始化（`bsd/net/if_gif.c`）；纯软件 |
| 38 | `:826` | `pfloginit();`（`#if PFLOG`） | `PFLOG` 在 RAPHAEL `NETWORKING_RELEASE` 是否启用需看 `PF` 配置（`core/0001 补丁:171-173` 有 `PF = [pf pflog]` 在 BASE）；当前若编译则初始化 pflog ifnet；纯软件 |
| 39 | `:832` | `ether_family_init();`（`#if NETHER>0`） | `bsd/net/ether_if_module.c:730-766`：`proto_register_plumber(PF_INET/PF_INET6, APPLE_IF_FAM_ETHERNET, ...)`（失败打印并 `goto done`，**返回错误但 bsd_init 忽略**）；`#if VLAN/BOND/IF_BRIDGE/IF_FAKE/IF_HEADLESS` 分别调对应 init；USB `ue0` 的 ifnet attach 在稍后 `raphael_kernel_usb_start` 中依赖 `dlil`+`ether` family 已注册，因此本步必须在 USB start 前完成（`core/0004` 的 hook 放在 `net_init_run()` 后符合此顺序）；纯软件/内存 |
| 40 | `:847` | `utun_register_control();` | utun 控制注册；纯软件 |
| 41 | `:849` | `ipsec_init();`（`#if IPSEC`） | IPsec 子系统初始化；纯软件/内存 |
| 42 | `:851` | `netsrc_init();` | net source 子系统初始化；纯软件 |
| 43 | `:852` | `nstat_init();` | network statistics 初始化；纯软件 |
| 44 | `:854` | `mptcp_control_register();`（`#if MPTCP`） | MPTCP 控制注册；纯软件 |
| 45 | `:858` | `rvi_init();`（`#if REMOTE_VIF`） | remote virtual interface init；纯软件 |
| 46 | `:862` | `if_redirect_init();`（`#if IF_REDIRECT`） | interface redirect init；纯软件 |
| 47 | `:866` | `kctl_test_init();`（`#if KCTL_TEST`） | DEV 测项；不编译 |
| 48 | `:874` | `net_init_run();` | `#if NETWORKING` 末尾，通知网络栈可用；`bsd_init.c:873` 注释“The the networking stack is now initialized so it is a good time to call the clients that are waiting for the networking stack to be usable.”；完成后 `core/0004` 立即执行 `raphael_kernel_usb_start()`（本卡目标观测终点前的最后一个主机点）；`net_init_run` 内部若 `net_init` 客户队列/回调失败可能 panic（网络子系统内部） |
| 49 | `core/0004` 插入（pinned `:874` 后、`:878` 前） | `raphael_kernel_usb_start();` + `raphael_kernel_usb_stage("stage: bsd_init pre-root-mount");` | 补丁 `:63-71`；`raphael_kernel_usb_start` 读 `/chosen/raphael-usb-mac`/`raphael-usb-peer-mac`、`ml_io_map` DWC3/HS PHY/GCC、`sm8150_usb_glue_start`、`raphael_kernel_usb_ifnet_start`（`ifnet_attach` ue0）、`IOCreateThread`；不阻塞 root mount（非零仅打印）；详见 PRE-08 §1/§2 |
| 50 | `:878` | `inittodr(0);` | **在 `net_init_run()` 和 USB start hook 之后**；`bsd/kern/kern_time.c:243+` 初始化系统时间（读 RTC/日历？RAPHAEL 无 IORTC，可能返回 0/打印；但不在 USB 启动前，非本卡必须跨过的前一卡点；仍记录：若 `inittodr` 等待 RTC service 可能成为 USB 后的下一卡点） |
| 51 | `core/0003` 插入（pinned `:878` 后） | `raphael_kernel_mount_root();` 失败即 **`panic("raphael: failed to mount read-only HFS+ root (status %d): %s")`**（补丁 `:297-325`） | USB start 之后、root mount；不属于本卡“到达 USB start”路径，但说明 USB hook 必须在挂载前 |

### 4.4 `bsd_init` 到 `net_init_run()` 之间最可能卡死/panic 的 5 个点（按风险排序）

1. **`IOKitInitializeTime()` 的 30 秒 `waitForService("IORTC")` + 无定时器中断死锁**（`bsd/kern/bsd_init.c:695` → `iokit/Kernel/IOStartIOKit.cpp:72-88` → `iokit/Kernel/IOService.cpp:6609-6639`）：
   - 固定 `t={30,0}`；无 IORTC 匹配 service；`SLEEPNOTIFYTO` 走 `IORecursiveLockSleepDeadline`（`IOService.cpp:316-317`）依赖 `assert_wait_deadline` 与内核 timer callout 唤醒；当前 GIC 未配置导致 CNTV 中断不投递，该线程**永久睡眠**（不是 30 秒后返回）；即便后续修好 GIC 定时器，30 秒阻塞也会超过 30 秒硬件看门狗（PRE-08 记录的 30s watchdog reset），且在 USB 日志通道启动前就会卡死。定位建议：在 `code 15`（`bsd_autoconf` 后）与 `code 14` 之间用更细锚点/或直接把 `code 15` 拆为 `IOKitInitializeTime` 前后两个锚点验证（本卡只给 16 个主锚点，主控实证时可按需扩展）。
   - 附带 `clock_initialize_calendar()`（`osfmk/kern/clock.c:1031+`）中 `kernel_sysctlbyname("kern.monotonicclock_usecs")` 失败仅降级 `has_monotonic_clock=0`，不是卡点。
2. **`vfsinit()` 后 `raphael_hfs_register()` 失败 panic**（`core/0002` 插入 `bsd_init.c:699` 后，补丁 `:100-110`；`bsd/raphael_hfs/raphael_hfs_builtin.c:175-205`）：`vfs_fsadd`/`hfs_init_zones`/`hfs_sysctl_register` 任一失败返回非 0 即原生 `panic("raphael: failed to register built-in HFS+")`；`vfsinit()` 本身对静态 `vfsconf` 逐项 `vfs_init`（`bsd/vfs/vfs_init.c:340-378`），若静态表/`vfs_sysctl` 分配（`kalloc_type(sysctl_oid, Z_WAITOK)`）或某个 `vfs_init` 失败也可能 panic。位于 `mbinit` 之前，若挂在此处 `code 15` 不亮。
3. **`bsd_bufferinit()` → `bufinit()` 的 buffer callout panic / `kmem_suballoc` KMS_NOFAIL**（`bsd/kern/bsd_init.c:689` → `bsd/dev/unix_startup.c:229-253` → `bsd/vfs/vfs_bio.c:2181-2236`）：`vm_set_buffer_cleanup_callout()` 若因任何先前调用已设置返回 `KERN_FAILURE` 则 **`panic("Couldn't register buffer cache callout for vm pressure!")`**（`:2233-2235`）；`mb_map`/`bsd_pageable_map` 的 `kmem_suballoc(... KMS_NOFAIL ...)`（`bsd_init.c:673`、`unix_startup.c:239-245`）失败会 panic；`bcleanbuf_thread_init()` 创建线程失败内部行为需注意。
4. **`mbinit()` / `nwk_wq_init()` 的 `VERIFY`/`panic_plain` 与分配失败**（`bsd/kern/bsd_init.c:715,753` → `bsd/kern/uipc_mbuf.c:2209-2520`、`bsd/net/nwk_wq.c:51-61`）：`VERIFY(nmbclusters != 0 && !(nmbclusters & 1))`（`uipc_mbuf.c:2315`，RELEASE 仍 active），`zalloc_permanent`/`mbuf_table_init` 的多个 `VERIFY`（`:2333-2408`）；`kernel_thread_start(mbuf_worker_thread_init)` 返回值未检查（`:2433`）若线程未起可能影响后续计时；`nwk_wq_init` 的 `kernel_thread_start` 失败走 `panic_plain`（`:55-58`）。`mbinit` 的内存规模由 `nmbclusters`（`mem_actual`/boot-arg `ncl`/`mbuf_pool` 计算，`unix_startup.c:272-329`）决定，物理内存探测异常会放大为分配/VERIFY 失败。
5. **`domaininit()` / `socketinit()` / `bsd_autoconf()` 链路中的注册 panic 与大量 protocols 初始化**（`bsd/kern/bsd_init.c:759,761,803`）：`in_dinit` 的 `proto_register_input(PF_INET, ...)` 失败直接 **`panic("%s: failed to register PF_INET protocol: %d")`**（`bsd/netinet/in_proto.c:318-322`）；`init_domain`/`attach_domain` 的 `VERIFY`（`uipc_domain.c:203-238`）；`socketinit` 的 `zone_create("socache zone", ...)`（`uipc_socket.c:434`）与 `in_pcbinit()`；`dlil_init` 的 `VERIFY(dlil_pending_thread_cnt == 0)` 与 SKYWALK 两 PE_get_default 属性互斥 `VERIFY`（`dlil.c:2303,2332-2335`）；`bsd_autoconf` 的 `kminit()` → `ttymalloc()` 与 `pseudo_inits` 表执行、`IOKitBSDInit()`（返回值被忽略但内部 `thread_call_allocate_with_options` 可能失败只影响后续 corefile）；`ether_family_init` 返回错误被忽略不 panic，但如果 `proto_register_plumber` 因重复/表满失败，后续 USB `ifnet_attach` 可能因 dlil family 未注册失败（`raphael_kernel_usb_start` 返回 `ERR_IFNET`=80，不 panic 但 USB 日志起不来）。

**已核对的任务卡点名顺序问题**：
- `domaininit`：`bsd/kern/bsd_init.c:761`，**在 `net_init_run()`（`:874`）之前**。
- `bsd_autoconf`：`:803`，**在 `net_init_run()` 之前**。
- `mbinit`：`:715`，**在 `net_init_run()` 之前**。
- `inittodr`：`:878`，**在 `net_init_run()` 之后**（且 `core/0004` 把 `raphael_kernel_usb_start()` 插在 `:874` 与 `:878` 之间，所以 USB start 在 `inittodr` 之前；`inittodr` 不是到达 USB start 的卡点）。
- pinned `bsd_init.c` 中不存在名为 `vm_initial` 的函数/调用；VM 初始化在更早的 `kernel_bootstrap`→`vm_mem_bootstrap`（未在 `bsd_init` 内）；`bsd_init` 里的 `vm_initial_limit_*` 只是 rlimit 默认值全局变量（`:653-655`）。

### 4.5 16 个推荐观测检查点（供 `raphael_post_step(code, val8)` 直接套用）

**显示覆盖说明（清屏风险事实）**：
- 本路径中唯一的屏幕初始化调用是 `osfmk/kern/startup.c:728` `initialize_screen(NULL, kPEAcquireScreen)`。当前实际运行中它是 **no-op**：`arm_init` 的 `PE_create_console()`（`pexpert/arm/pe_init.c:537-550`）因 `PE_state.video.v_display==0` 调 `PE_initialize_console(&PE_state.video, kPETextMode)`（`:548`）→ `initialize_screen(&PE_state.video, kPETextMode)`（`pexpert/arm/pe_init.c:208/214/239` 的 `PE_initialize_console` 实现）→ `boot_vinfo` 非 NULL 且 `v_baseAddr==0` 走 `osfmk/console/video_console.c:2854-2860` 的 "No video" 分支，置 `gc_acquired = TRUE`（`:2860`）；到 `startup.c:728` 时 `boot_vinfo==NULL` 直接跳过 `:2804-2931`，进入 `case kPEAcquireScreen` 后 `if (gc_acquired) break;`（`:2944-2946`）。因此当前启动路径中 **`initialize_screen` 不会重画/清屏/覆盖我们通过 `ml_io_map` 或物理地址写入 framebuffer 的 POST 码**（`core/0001` 的 early stage splash 也走直接 framebuffer 物理映射，`raphael_early_stage` 同理）。
- 分组依据：按执行顺序，位于 `kbt_initialize_screen`（`startup.c:728`）**之前**的锚点 code 1..10 归为 “pre-screen 风险组”（若未来配置改变如给 `boot_args` 填 `Video`/令 `gc_acquired=FALSE`/使用 `kPEAcquireScreen` 非 no-op 路径或换用 `vc` 控制台，则这些码可能被 `vc_progress_set/gc_enable` 覆盖）；位于 `initialize_screen` 及 `vm_commpage_text_init` **之后**的 code 11..16 为 “post-screen 安全组”（即使屏幕被重画后仍不会被覆盖，若采用 console text 可能只影响文本但我们的 POST 走 framebuffer 独立写）。`core/0008` 的 deferred kprintf 只在 `startup_phase >= STARTUP_SUB_OSLOG` 时刷新早期日志缓冲区到 `console_write_unbuffered`（`pe_kprintf.c:121-170` 补丁 hunk），不触碰屏幕像素。
- 测试 `tests/test_post_pmap_startup_bootstrap_model.py` 将上述分组固化为不变量：`pre_screen = {1..10}`、`post_screen = {11..16}`、所有锚点 stage 索引严格递增、同源文件行号严格递增、锚点 `(source,line)` 互不重复。

| code | 锚点上下文（精确语句锚点） | 目标文件:函数:行号 | 覆盖的阶段/判断 |
| --- | --- | --- | --- |
| 1 | `kernel_startup_initialize_upto(STARTUP_SUB_OSLOG);` 之后（下一语句 `#if CONFIG_UBSAN_MINIMAL` 之前） | `osfmk/kern/startup.c:453`（`kernel_bootstrap`） | OSLOG 子系统（含 firehose/logmem/log_queue/stream 及 KTRACE/PERCPU/EVENT/CODESIGNING）全部完成；用于确认已越过 `pmap_startup` 并进入 OSLOG 之后 |
| 2 | `kernel_startup_initialize_upto(STARTUP_SUB_MACH_IPC);` 之后（`PMAP_ACTIVATE_KERNEL` 之前） | `osfmk/kern/startup.c:499`（`kernel_bootstrap`） | console_init/stackshot_init/sched_init/mac_policy_init + MACH_IPC(42 条) 完成；若 1 亮 2 不亮则卡在 `console_init`（KMA_NOFAIL）/`sched_init`/`mac_policy_init`/`ipc_init` 等 |
| 3 | `code_signing_configuration(NULL, &cs_config);` 之后（`task_init` 之前） | `osfmk/kern/startup.c:535`（`kernel_bootstrap`） | 覆盖 PMAP_ACTIVATE_KERNEL/mapping_free_prime/machine_init/thread_machine_init_template/clock_init/thread_group_init/coalitions_init/code_signing_init/configuration；若 2 亮 3 不亮优先查 `mapping_free_prime` panic 或 `coalitions_init`/`thread_group_init` |
| 4 | `thread_deallocate(thread);` 之后、`load_context(thread);` 之前（`kernel_thread_create` 已成功且无 `panic("kernel_bootstrap: result...")`） | `osfmk/kern/startup.c:593/596`（`kernel_bootstrap`） | 覆盖 task_init/thread_init/restartable_init/workq_init/turnstiles_init/page_worker_init/mach_init_activity_id/host_statistics_init/exception_init/sfi_init 与 `kernel_thread_create`；3 亮 4 不亮查 `task_init`/`sfi_init`/线程创建 panic |
| 5 | `thread_daemon_init();` 之后、`kernel_startup_initialize_upto(STARTUP_SUB_THREAD_CALL);` 之前 | `osfmk/kern/startup.c:638`（`kernel_bootstrap_thread`） | `load_context` + `idle_thread_create` + `sched_startup` + `thread_daemon_init` 完成；4 亮 5 不亮查 `load_context`/`idle_thread_create`/`sched_startup` |
| 6 | `kernel_startup_initialize_upto(STARTUP_SUB_THREAD_CALL);` 之后（`suspend_cluster_powerdown` 之前） | `osfmk/kern/startup.c:643`（`kernel_bootstrap_thread`） | THREAD_CALL 6 条（`thread_call_initialize` daemon 线程、`__smr_cpu_init_thread` 等）完成 |
| 7 | `kernel_startup_initialize_upto(STARTUP_SUB_SYSCTL);` 之后（`vm_kernel_addrperm = ...` 之前） | `osfmk/kern/startup.c:691`（`kernel_bootstrap_thread`） | 覆盖 thread_bind/mapping_adjust/clock_service_create/device_service_create/phys_carveout_init/kdp_init/alternate_debugger_init/hv_support_init/bootprofile_init + SYSCTL(1735 条，含 `/chosen`、`/product` 读取)完成；7 不亮可二分 6→7 间模块 |
| 8 | `PE_init_iokit();` 之后（`assert(ml_get_interrupts_enabled() == FALSE);` 之前） | `osfmk/kern/startup.c:708`（`kernel_bootstrap_thread`） | IOKit 基础（`InitIOKit`/`IOLibInit`/`gRootNub`）建立完成；7 亮 8 不亮查 `PE_init_iokit` 内部 panic |
| 9 | `kernel_startup_initialize_upto(STARTUP_SUB_EARLY_BOOT);` 之后、`spllo()` 之前 | `osfmk/kern/startup.c:717`（`kernel_bootstrap_thread`） | EARLY_BOOT 12 条完成（`vm_pageout_create_gc_thread` panic 点、`procinit`、`ulock_initialize`、`IOResolveCoreFilePath`、`lockdown_mode_init` 等）；此时仍在 DAIF 全屏蔽状态 |
| 10 | `(void) spllo();` 之后、`initialize_screen(NULL, kPEAcquireScreen);` 之前 | `osfmk/kern/startup.c:723`（`kernel_bootstrap_thread`） | **关键中断检查点**：`DAIFClr` 打开 FIQ/IRQ 后立即落下；9 亮 10 不亮/反复重启即暴露 §4.2 的中断/`sleh_irq`/`sleh_fiq` 风暴或 `initialize_screen` 前异常（注意当前 `initialize_screen(NULL,...)` 为 no-op，10 放在它之前能把 spllo 本身与屏幕逻辑分开） |
| 11 | `vm_commpage_text_init();` 之后（`#if CONFIG_MACF mac_policy_initmach` 之前） | `osfmk/kern/startup.c:734`（`kernel_bootstrap_thread`） | 越过 `initialize_screen(NULL,kPEAcquireScreen)`（当前 no-op）与 `vm_commpage_init`/`vm_commpage_text_init`；也是首个 post-screen 安全锚点，用于区分 10 后的 spllo/首次中断与 commpage 初始化卡点 |
| 12 | `kernel_bootstrap_log("trust_cache_init");` 之后、`trust_cache_runtime_init();` 之前 | `osfmk/kern/startup.c:766-769`（`kernel_bootstrap_thread`） | 覆盖 mac_policy_initmach/dtrace_early_init/sdt_early_init（CODE_SIGNING_MONITOR=0 的 csm 块跳过）；12 亮 13 不亮直接锁定 **`trust_cache_runtime_init()` 的 AMFI/img4 NULL panic** |
| 13 | `load_static_trust_cache();` 之后、`STARTUP_SUB_LOCKDOWN` upto 之前 | `osfmk/kern/startup.c:772`（`kernel_bootstrap_thread`） | 越过 trust cache 运行时与静态加载（若实现已修好）；13 不亮而 12 亮也可查 `load_static_trust_cache` 的 panic 分支（属性尺寸/偏移/静态 module load 失败） |
| 14 | `PE_lockdown_iokit();` 之后、`vm_set_restrictions` 之前 | `osfmk/kern/startup.c:807`（`kernel_bootstrap_thread`） | 覆盖 `STARTUP_SUB_LOCKDOWN`（无回调，仅置 phase=~0u）、`OSKextRemoveKextBootstrap`、`mbuf_tag_init`、`machine_lockdown`（`arm_vm_prot_finalize` 释放 `__BOOTDATA`/收紧 `__DATA_CONST`）与 `PE_lockdown_iokit`（`StartIOKitMatching`）；13 亮 14 不亮查 OSKext/lockdown/IOKit matching panic；同时验证 framebuffer `ml_io_map` 在 lockdown 后仍可写 |
| 15 | `bsd_autoconf();` 之后（`dtrace_postinit` 之前） | `bsd/kern/bsd_init.c:803`（`bsd_init`） | 覆盖 bsd_init 前半段：throttle_init/kauth_init/kernproc→kmem_suballoc/bsd_bufferinit/**IOKitInitializeTime**/vfsinit/**raphael_hfs_register**/proc_uuid_policy_init/mcache_init/**mbinit**/audit/knote/eventhandler/aio/pthread/pshm/psem/nwk_wq_init/dlil_init/socketinit/**domaininit**/iptap/skywalk/necp/netagent/memorystatus/sysctl_mib_init/bsd_autoconf；14 亮 15 不亮首要查 30s IORTC wait 死锁或 bufinit/HFS/mbinit/domaininit panic |
| 16 | `net_init_run();` 之后、`core/0004` 插入的 `raphael_kernel_usb_start();` 之前（即 `bsd_init_kprintf("calling inittodr")` 之前） | `bsd/kern/bsd_init.c:874`（`bsd_init`；`core/0004` 插入点） | 覆盖 bsd_init 后段：dtrace_postinit/loopattach/gif/pflog/ether_family_init/utun/ipsec/netsrc/nstat/mptcp/rvi/if_redirect/net_init_run；16 亮表示已到达 USB/UDP glue 挂载点（`raphael_kernel_usb_start` 在此之后立即执行，`inittodr(0)` 在其后），若随后 USB 失败看 `core/0004` printf 的错误码（PRE-08 §3.1） |

**使用要点**：
- 所有 code 1..16 的 `val8` 可统一填 `code`（1..16）或按主控既有 `raphael_post_step(code, val8)` 约定填阶段值/魔数；建议 `code` 用上表列号作为行号/格位，`val8` 写入递增的 8-bit 阶段序号以便肉眼/截图读取。
- 建议 POST 绘制函数在每步用直接 framebuffer 映射（不经 `vc` 控制台的 `gc_ops`），并只写独立双排区域（不与 `core/0001` early stage 色带/ABL splash 区域重叠）；当前 `initialize_screen` 为 no-op，但代码 1..10 仍被模型标记为 pre-screen 风险组，若未来改动视频路径应优先保留 code 11..16 作为安全组并将关键判断前移到 code 11 之后或改用独立 framebuffer 自检。
- `kernel_bootstrap` 的 `code 1..4` 都在 `load_context` 切换到 `kernel_bootstrap_thread` 之前（同一启动 CPU 栈上下文）；`code 5..16` 在 `kernel_bootstrap_thread` 线程上下文。若 4 不亮但前面亮，优先看 `kernel_thread_create`/`load_context` 的 panic（无屏幕文本输出，只能靠色带）。

---

## 5. 模型测试与变异验证说明（`tests/test_post_pmap_startup_bootstrap_model.py`）

- **纯标准库离线**：只 `import` `dataclasses/os/pathlib/subprocess/sys/unittest`；文件路径全部由 `Path(__file__).resolve().parents[1]` 拼出，不读 `/tmp`、仓外用户目录、设备节点或网络；不依赖 CI `kernel.macho` 或私有 ADT。补丁/ADT 断言只读：`kernel/patches/xnu-11215.81.4/core/0001/0002/0003/0004/0006/0008`、`boot/adt/adtlib.py`、`boot/integrate.py` 和本报告。
- **数据结构**：
  - `RAPHAEL_MACROS`：RAPHAEL 编译宏模型（`HAS_GIC_V3=False`、`USE_APPLEARMSMP=False`、`XNU_MONITOR=False`、`CONFIG_SPTM=False`、`MACH_ASSERT=False`、`KPERF=True`、`CONFIG_MACF/COALITIONS/THREAD_GROUPS/SFI/DTRACE/TELEMETRY/...`；`XNU_HANDLE_MCC=False`、`CONFIG_PROB_GZALLOC=False`、`CONFIG_EXCLAVES=False`、`CONFIG_XNUPOST=False`、`CONFIG_IOTRACE/KCOV=False`、`CONFIG_DEFERRED_RECLAIM=True` 等）；`derive_macros()` 推导 `PMAP_CS_PPL_MONITOR`/`CODE_SIGNING_MONITOR_PREFIX`/`pe_init_fiq_empty`/`trust_cache_runtime_panics`/`machine_lockdown_ppl` 等派生事实。
  - `STARTUP_CALLBACKS`：KMEM..EARLY_BOOT 的有名回调（subsystem、rank、函数、源文件:行号、门控表达式）；`gate_active()` 用受限表达式求值，可对变异宏重算。
  - `KERNEL_BOOTSTRAP_STAGES`（30 阶段）、`KERNEL_BOOTSTRAP_THREAD_STAGES`（36 阶段）、`BSD_INIT_STAGES`（49 阶段，含 `core/0002` 的 `bsd_raphael_hfs_register`、`core/0004` 的 `bsd_raphael_kernel_usb_start` 及 `net_init_run`/`inittodr` 的强制顺序）。
  - `ANCHORS`：16 个推荐检查点的 `code/stage_id/source/line/context/pre_screen_risk`。
- **断言矩阵**：
  - (a) `test_anchor_order_strict_and_non_overlapping`：16 个 code 严格为 1..16、`(source,line)` 唯一（互不重叠）、stage 索引按 `ALL_STAGES` 严格递增、`startup.c` 与 `bsd_init.c` 同文件行号严格递增。
  - (b) `test_screen_clear_risk_grouping_matches_order_facts`：pre-screen 组恒为 code 1..10、post-screen 组恒为 code 11..16；`kbt_spllo` 索引 < `kbt_initialize_screen` 索引 < `kbt_vm_commpage_text_init` 索引；code 10 锚定 `kbt_spllo`、code 11 锚定 `kbt_vm_commpage_text_init`、code 16 锚定 `bsd_net_init_run`。
  - (c) `test_main_patch_context_and_adt_facts` / `test_analysis_document_mentions_key_conclusions`：断言 `core/0004` 中 `net_init_run();` < `raphael_kernel_usb_start();` < `raphael_kernel_usb_stage("stage: bsd_init pre-root-mount")` < `inittodr(0);`；`core/0002` 中 `vfsinit();` < `if (raphael_hfs_register() != 0)` < `calling proc_uuid_policy_init`；`core/0001` 含 RAPHAEL `NO_MONITOR`/`ARM_ARCH_TIMER`/`-DARM64_BOARD_CONFIG_RAPHAEL`/`-fno-ptrauth-*` 且**不含** `HAS_GIC_V3`/`XNU_MONITOR`/`CONFIG_SPTM`/`KERNEL_INTEGRITY_KTRR`/`CTRR` 的定义；`core/0008` 含 `startup_phase >= STARTUP_SUB_OSLOG`/`EARLY_KLOG_CAP`/`early_klog_done`；`core/0006` 含 `raphael-boot-version`/`raphael-kernel-sha256`；`boot/adt/adtlib.py` 含 USB MAC 属性且不含 `TrustCache`/`AuxKC`，`boot/integrate.py` 含三个 `/chosen` 注入名且不含 `TrustCache`/`AuxKC`。
  - `test_callbacks_only_active_under_matching_macros`/`test_registry_model_reconciles_to_built_table_counts`：断言 OSLOG=5（`oslog_init_msgbuf` 仅 `CONFIG_XNUPOST=True` 出现）、THREAD_CALL=6（`mcc_logging_init` 仅 `XNU_HANDLE_MCC=True` 出现）、EARLY_BOOT=12（`pgz_init` 需 `CONFIG_PROB_GZALLOC=True`；x86 才启用 `lockdown_mode_init_async`；exclaves/iotrace/kcov 不出现）、EXCLAVES/LOCKDOWN 0；KMEM/PERCPU/MACH_IPC 有名+家族计数与 CI 启动表旁证一致。
  - (d) **2 个变异负例（子进程只跑单一 `test_mutation_target_only` 方法，防止递归）**：
    1. `test_mutation_1_forbidden_macro_has_gic_v3_enabled`：子进程 `PRE11_MUTATION_MODE=macro_has_gic_v3`，把 `HAS_GIC_V3=True` 交给 `validate_startup_model` → `validate_configuration` 抛 `ModelError("macro HAS_GIC_V3 must not be enabled in RAPHAEL")`，子进程 unittest 失败非零退出（父断言 `rc != 0` 且输出含 `HAS_GIC_V3`）。
    2. `test_mutation_2_swapped_anchor_order_detected`：子进程 `PRE11_MUTATION_MODE=anchor_swap`，把 code 9/10 的 `Anchor` 对象互换后 `validate_anchors` 检测 code 顺序非法（`anchor codes must be 1..16 in order` 或 `strictly increasing`），非零退出（父断言 `rc != 0` 且输出含 `strictly increasing`）。
  - 运行方式：`python3 -m unittest tests.test_post_pmap_startup_bootstrap_model`；全量 `./tools/check` 也会自动发现该文件。

---

## 6. Open items 与未验证项（纯主机预研边界）

1. **`trust_cache_runtime_init()` 的 AMFI/img4 前置没有真机验证**：本卡结论基于 pinned 源码“全树无 `amfi_interface_register`/`img4_interface_register` 调用者”+本仓无注册模块+CI 镜像字符串存在这两条 panic 文本；但真机上是否可能存在引导器/其它预链模块/隐藏注册路径，仍需在下一轮把观测锚点 code 12 落在 `trust_cache_runtime_init()` 之前实测确认（预期控制流：12 亮 -> 13 不亮；若 13 亮则说明存在未计入的接口注册，需立即记录）。
2. **`IOKitInitializeTime()` 的 `waitForService("IORTC")` 在真机上是否因无 IORTC 而睡满 30 s 或由于无 GIC 定时器中断永久不醒**：源码静态推导两者都成立（当前无 IORTC 且无 GIC）；但若主控在 `pmap_startup` 修复后同步引入 GIC/定时器（PRE-04 方案），行为会从“永久死锁”变为“30 s 阻塞/看门狗复位”；无论哪种都需要在 USB start 之前处理（最可能是补一个最小 IORTC 资源/提前跳过或适配补丁，属后续任务）。`inittodr(0)` 位于 USB hook 之后，其等待 RTC 的行为不在本卡“跨到 USB start”路径内。
3. **`spllo()` 后 GIC 硬件实际状态未读回**：本卡按 ARM GICv3 复位态推断无 IRQ/FIQ；若 SM8150 引导链在 EL3/EL2 遗留 `GICD_CTLR`/`GICR_ISENABLER0`/`ICC_IGRPEN*` 使能或安全中断路由，则 code 10（spllo 后）可能立即挂入 `sleh_irq` 空指针或 `sleh_fiq` 无 EOI 循环。需要下一轮在 `spllo()` 前只读 `GICD_CTLR`/`GICR_ISENABLER0`/`CNTV_CTL_EL0`/`CurrentEL`/`SCR_EL3` 取证，并优先在 `code 10` 附近设置观测。
4. **ADT `chosen/memory-map` / `TrustCache` 在本机 D22AP 基础模板中的实际存在性**：`boot/adt/adtlib.py` 不注入该节点；PRE-07 记录 `arm_vm_prot_init` 的 `assert(err==kSuccess)` 在 RELEASE 为空且已通过 b2(5)，说明至少未触发其 panic 分支，但无法由主机只读确认模板中是否存在空 memory-map 节点；该点影响 `load_static_trust_cache` 是打印 `unable to find chosen/memory-map` 还是 `no external trust caches found`（两者都不 panic），不影响首要的 trust_cache_runtime_init 阻断。
5. **本卡未触碰真机/未运行 `tools/device`、未生成/修改任何代码或补丁/未验证 `raphael_post_step` 的实际调用签名**（该函数由主控观测分支提供）；16 个锚点为文本提案，需主控在观测分支按实际 POST 布局套用；其 `code` 1..16 与上下文行锚点已固化在模型测试中。
6. **`core/0006` 新增的两个 `SYSCTL_PROC` 是否计入 CI 表 SYSCTL=1735**：本卡 CI 二进制对应 `main` 含 `core/0006`（patches 共 0001..0008），模型将其视为 SYSCTL 字面条目；若后续补丁增减 SYSCTL OID，总数会相应变化，以实际构建表为准（结论中使用的“1735”已注明是 CI 旁证，不作为本卡修改约束）。
7. **`kernel_lockdown` 后 `__DATA_CONST`/`__BOOTDATA` 约束对现有外部模块的逐符号审计**：本卡只读确认 `link/0001` 将外部对象追加到链接 list 且常规函数/数据落常规段、未检查每个现有模块 object 的 section 归属；后续若发现外部模块符号落入 `__KLD`/`__KLDDATA`/`__BOOTDATA` 或可写变量落入 `__DATA_CONST`，需在该模块与链接脚本层修正（属实现任务，不在本卡白名单）。
8. **未读取/未依赖任何仓外私有输入或 `/tmp` 大文件做判定**：证据目录 `<worktree>/artifacts/pre11-post-pmap/` 仅记录本卡的只读命令输出、CI run 信息与清理记录；测试不在运行时访问它们。
