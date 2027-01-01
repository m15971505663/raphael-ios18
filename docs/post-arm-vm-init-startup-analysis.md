# `arm_vm_init` 返回后至 `raphael_kernel_bringup` 启动序列与卡点预研（T-M1-PRE-09）

> 纯主机只读源码取证与双实现阶段门控模型报告。本卡**未修改任何既有文件、补丁、manifest、profile 或任务卡状态**，未运行 `tools/xnu-tree`，未触碰手机/队列/`fastboot`/`adb`，未合并 `main`、未 `push`。对 pinned XNU bare 仓（`<xnu-bare>` = `research/xnu/xnu.git`）仅执行 `git --git-dir=... show/grep` 只读命令；对兄弟观测 worktree（`worktrees/overnight-m1-guard`）仅只读补丁文本。
> 配套主机模型测试：`tests/test_post_arm_vm_startup_model.py`（纯标准库 `unittest`，离线运行）。

## 0. 固定版本、引用约定与 RAPHAEL 编译期配置事实

### 0.1 固定版本与行号约定

| 来源 | 固定版本 / 位置 | 说明 |
| --- | --- | --- |
| 本仓基线 | `5e24d02ef2747232e1a1ed0d2785189f061f8e92`（分支 `feat/T-M1-PRE-09`） | 下文 `drivers/`、`boot/`、`kernel/`、`boards/` 行号均以该 worktree 实际文件为准 |
| pinned XNU | commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`（`pins/xnu.toml:19`，tag `xnu-11215.81.4`） | `osfmk/arm/arm_init.c` 等未注明“补丁行”的行号均指 **pinned 未打补丁源码** 行号 |
| 本仓 XNU 补丁 | `kernel/patches/xnu-11215.81.4/core/0001` .. `0007`（本仓正式系列共 7 个 core 补丁） | 插 `raphael_kernel_bringup` 的是 **`core/0001`**（不是 `core/0007`；本仓 `core/0007` 是 physmap twig 对齐补丁） |
| overnight 观测补丁（只读参考） | `worktrees/overnight-m1-guard/kernel/patches/xnu-11215.81.4/core/0007-add-overnight-arm-init-checkpoint-bars-for-m1-window.patch` | **不在本分支基线内**，下文简称“overnight `0007` 补丁”，行号指该补丁文件自身行号（如 `:138`、`:146`、`:154`） |
| D22AP ADT 本地只读核对 | `<inputs>/apple/<d22ap>/base-d22ap.adt`（本机 gitignored 模板，仅用 `boot/adt/adtlib.py` 解析节点名/属性名/非敏感数值） | 脱敏为 `<inputs>` 占位；与 T-M1-PRE-04 相同方法。模型测试**不读**该文件，只读本仓补丁 |
| 相关前序报告 | `docs/gic-timer-route-analysis.md`（T-M1-PRE-04）、`docs/psci-smp-xnu-wiring-analysis.md`（T-M1-PRE-05）、`docs/ufs-init-sequence-analysis.md`（T-M1-PRE-06）、`docs/early-console-options-analysis.md`（T-M1-PRE-03） | 只读交叉引用 |

文本引用格式统一为纯文本 `<path>:<行号>`（不引用个人绝对路径，不写已废弃旧仓全名）。行号引用若带区间写作 `<path>:<起>-<止>`。

### 0.2 RAPHAEL 配置宏在 pinned `arm_init` 条件编译中的取值依据

RAPHAEL 的 `MASTER.arm64.raphael` 由 `kernel/patches/xnu-11215.81.4/core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch:97` 新建（下文简称 `core/0001 补丁`，引用其 `:行号`）。机器宏在 `core/0001 补丁:408` 定义：

```
MACHINE_FLAGS_ARM64_RAPHAEL = -DARM64_BOARD_CONFIG_RAPHAEL -mcpu=cortex-a76 -D__ARM_ARCH_8_2__=1 -fno-ptrauth-calls -fno-ptrauth-returns -fno-ptrauth-intrinsics
```

`board_config.h` 的 RAPHAEL 块包含 `RAPHAEL.h` 并定义 `MAX_L2_CLINE=6`、`MAX_CPUS=8`、`MAX_CPU_CLUSTERS=2`、`CORE_NCTRS=2`（`core/0001 补丁:853-870`，`MAX_CPUS` 在 `:867`）。

| 宏 / 选项 | RAPHAEL 实际取值 | 源码与补丁行号依据 |
| --- | --- | --- |
| `__arm64__` | **1** | arm64 编译目标（`core/0001 补丁:408`） |
| `HAS_GIC_V3` | **未定义（预处理器 0）** | `RAPHAEL.h`（`core/0001 补丁:815-832`）与 `board_config.h` RAPHAEL 块均未定义；`docs/gic-timer-route-analysis.md:50` 亦核实。因此 `pe_init_fiq` 编译为 `pexpert/arm/pe_fiq.c:173-176` 的**空函数体** |
| `HAS_IPI` | **未定义（0）** | `RAPHAEL.h` 未定义；后果是 `ml_cpu_signal` 走 `osfmk/arm64/machine_routines.c:250-253` 的 `panic("Platform does not support ACC Fast IPI")` |
| `USE_APPLEARMSMP` | **未定义（0）** | `board_config.h` RAPHAEL 块（`core/0001 补丁:853-870`）未定义；`docs/psci-smp-xnu-wiring-analysis.md:16` 核对 `AppleARMSMP.cpp` 主体因此裁空 |
| `HAS_CLUSTER` / `NO_CLUSTER` | `HAS_CLUSTER` **未定义** | 同上（`docs/psci-smp-xnu-wiring-analysis.md:16`） |
| `APPLE_ARM64_ARCH_FAMILY` | **未定义（0）** | 该宏只在 `pexpert/pexpert/arm64/apple_arm64_common.h:46` 定义，而全 pinned 树只有 `H13.h`/`H14.h`/`H15.h`/`H16.h`/`VMAPPLE.h` include `apple_arm64_common.h`；`RAPHAEL.h`（`core/0001 补丁:815-832`）不包含它，编译宏也无 `-DAPPLE_ARM64_ARCH_FAMILY` |
| `ARM_ARCH_TIMER` | **定义（1）** | `core/0001 补丁:822` `#define ARM_ARCH_TIMER`；使用架构通用定时器 `CNTVCT`/`CNTV_CTL` 而非 Apple AGT 寄存器（`osfmk/arm64/machine_routines.c:2331-2336` `KERNEL_TIMEBASE(reg)` 在 `HAS_APPLE_GENERIC_TIMER` 未定义时为原样 `"CNT..."`） |
| `HAS_APPLE_GENERIC_TIMER` / `HAS_ACNTVCT` | **未定义（0）** | `RAPHAEL.h` 未定义；故 `nonspeculative_timebase` 走 `osfmk/arm64/machine_routines.c:2374-2383` 的 `isb` + `CNTVCT_EL0` 分支 |
| `NO_MONITOR` / `MONITOR` / `XNU_MONITOR` | `NO_MONITOR=1`；`MONITOR`/`XNU_MONITOR` 未定义 | `core/0001 补丁:819`；`core/0001 补丁:579-590` 注释明确 RAPHAEL 不定义 `XNU_MONITOR`/`PMAP_CS` 并提供空 `ml_enable_monitor` |
| `CONFIG_SPTM` | **0** | `makedefs/MakeInc.def` pinned 行 33 `SPTM_ENABLED_SOCS_MacOSX = t8132`（对应 `core/0001 补丁:396` 上下文），`RAPHAEL` 不在其中 |
| `nos_arm_asm` | **开启** | `core/0001 补丁:134` `KERNEL_BASE` 含 `nos_arm_asm`；因此 `osfmk/conf/files.arm64:72` `machine_routines_apple.c optional nos_arm_asm` 被编译 |
| `configure_timer_apple_regs` / `configure_misc_apple_regs` | 空函数体 | `osfmk/arm/machine_routines_apple.c:155-157` 与 `:57-62`（非 Apple 平台桩）；`configure_late_apple_regs` 本体包在 `#if APPLE_ARM64_ARCH_FAMILY`（`:67-152`）内，RAPHAEL 不编译该符号，`arm_init.c:644-646` 调用点同宏裁掉 |
| `DEVELOPMENT` / `DEBUG` | **0 / 0**（RELEASE 配置） | `kernel/subsystems/core-kernel/manifest.toml:29` `limits` 明确“macOS CI uses RELEASE config”；`core/0001 补丁:135` 显示 `KERNEL_RELEASE = [ KERNEL_BASE ]`（不含 `development`/`debug`/`mach_assert`），`core/0001 补丁:201` `RELEASE` 组合使用 `KERNEL_RELEASE`/`PERF_DBG_RELEASE` 等 |
| `KPERF` | **1（编译）** | `core/0001 补丁:174-175`：`PERF_DBG_BASE` 含 `kperf`（对应 `config/MASTER:630` `options KPERF # <kperf>`），`PERF_DBG_RELEASE` 含 `PERF_DBG_BASE`。因此 `osfmk/conf/files:350` `kptimer.c optional kperf` 编译，`arm_init.c:652-655` 的 `kptimer_curcpu_up()` **会执行**。`CPU_COUNTERS_BASE` 虽为空（`core/0001 补丁:173`），但 `kptimer.c` 只 `optional kperf`（`kperf_kpc.c` 才是 `optional kperf config_cpu_counters`，`files:351`） |
| `SCHED_HYGIENE_DEBUG` | **0（RELEASE 不含）** | 只在 `PERF_DBG_DEV`/`PERF_DBG_DEBUG` 列表（`MASTER.arm64.raphael` 的 `PERF_DBG_RELEASE` 不含 `sched_hygiene_debug`，`core/0001 补丁:174-177`） |
| `HIBERNATION`（预处理宏） | **0（未启用）** | `HIBERNATION` 配置变量两个分支均为空 `[ ]`（`core/0001 补丁:158-162`），`IOKIT_BASE` 中的 `HIBERNATION` 展开该空变量；未选 `<hibernation>` option 组。即使极端配置误开，`pal_hib_init` 也在 `arm_init.c:661-663` 的 `#if HIBERNATION` 内 |
| `WITH_CLASSIC_S2R` | **未定义（0）** | 全 pinned 树 `git grep` 无 `#define WITH_CLASSIC_S2R`、无 `options ... WITH_CLASSIC_S2R`，只有 `#if WITH_CLASSIC_S2R` 消费点（如 `osfmk/arm/arm_init.c:572`），未定义标识符在 `#if` 中求值为 0 |
| `__ARM_PAN_AVAILABLE__` | **1** | `core/0001 补丁:821` `#define __ARM_PAN_AVAILABLE__ 1`（Cortex-A76/A55 ARMv8.2 硬件支持 PAN），故 `arm_init.c:537-539` 的 `msr pan` 会执行 |

**抢占与中断的真实状态**：`arm_init.c:479` `thread->machine.preemption_count = 0`（在 `arm_vm_init` **之前**）使 C 层互斥锁的 preemption level 检查为 0（注释 `:473-478` 明确此时无其它线程可切换，调度尚未真正运行）；而硬件中断开关 `DAIF` 一直保持屏蔽——`fiq_context_init` 在 `osfmk/arm64/machine_routines.c:2587` 断言 `ml_get_interrupts_enabled() == FALSE` 即直接证据，直到 `kernel_bootstrap` 后段 `osfmk/kern/startup.c:723` `(void) spllo()` 才打开中断（在 `machine_startup` 之后，晚于 `raphael_kernel_bringup`）。

---

## 1. 精确调用时间线（严格区分 `arm_vm_init` 前与后）

### 1.1 `raphael_kernel_bringup` 的真实插入位置

- 插入补丁：**`kernel/patches/xnu-11215.81.4/core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch`**。
  - 外部声明：补丁 `:425` `+extern int raphael_kernel_bringup(boot_args *args);`（上下文在 `osfmk/arm/arm_init.c` diff 块，块头在补丁 `:412`）。
  - 调用与失败 panic：补丁 `:484-500` hunk `@@ -674,6 +706,17 @@ arm_init(`：插在 pinned `osfmk/arm/arm_init.c:676` `__stack_chk_guard &= ~(0xFFULL << 8);` 之后、`arm_init.c:677` `machine_startup(args);` 之前。核心三行在补丁 `:494-497`：
    - `:494` `+	int bringup_status = raphael_kernel_bringup(args);`
    - `:495` `+	if (bringup_status != 0) {`
    - `:496` `+		panic("%s: raphael kernel bringup failed (%d)", __FUNCTION__, bringup_status);`
  - 其它 `core/` 补丁核对：`core/0002`（内置 Apple OSS HFS+ 注册）与 `core/0003`（`bsd_init` 根挂载改调 `raphael_kernel_mount_root`，补丁 `core/0003-...patch:308-312`）和 `core/0004`（`bsd_init` 在根挂载前启动 USB glue，补丁 `core/0004-...patch:63-71`）以及 `core/0006`（`/chosen` boot metadata sysctl）都**不改 `arm_init`**。`core/0005` 改 HFS 读写根挂载标志，`core/0007` 只改 `arm_vm_init.c` 的 physmap twig 对齐（`core/0007-...patch:11-15`）。

### 1.2 `configure_timer_apple_regs()` 到 `arm_vm_init` 的完整真实语句序列（全部在 `arm_vm_init` 之前执行）

> **关键纠偏**：`machine_set_current_thread`、`cpu_bootstrap`、`rtclock_early_init`、`timer_call_init`、`cpu_init`、`processor_bootstrap` **全部在 pinned `arm_init.c` 的 `arm_vm_init`（:566）之前**（:471–:494），不在 `arm_vm_init` 之后！overnight `0007` 补丁头部注释（其补丁 `:6`）提到 band1 `phase_bar` 0..7 的早期映射，但当前补丁 diff **实际只插入 `raphael_arm_init_phase_bar(0)`（`:120`）与 `raphael_arm_init_phase_bar(1)`（`:128`）两条**，并不存在 `phase_bar(2..7)` 插桩。且 `machine_set_current_thread` 等在 pin 的真实行号顺序为 `:471, :480, :482, :485, :490, :492, :494`。

| pinned 行号（`osfmk/arm/arm_init.c`） | 语句 / 代码块 | RAPHAEL 条件成立性 | 现有色带覆盖与风险要点 |
| --- | --- | --- | --- |
| `:382` | `PE_init_platform(FALSE, args);` | 无条件执行 | overnight **band0 idx3**（`bar_low(3)`，`0007` 补丁 `:112`）在其后点亮。内部 `pe_init.c:419-445` 初始化 `PE_state` 并调 `pe_identify_machine`（读 `/cpus` 运行核 `timebase-frequency` 等，`pe_identify_machine.c:45-80`；`boot/adt/adtlib.py:437` 已写入 `board.toml:1256` 的 `19200000` Hz）与 `:532` `pe_init_debug` |
| `:385` | `configure_timer_apple_regs();` | `#if __arm64__` 成立，但函数体**为空** | `osfmk/arm/machine_routines_apple.c:155-157`；不访问任何寄存器，仅真机已验证跑过该空桩 |
| `:386-387` | `wfe_timeout_configure();` / `wfe_timeout_init();` | 无条件执行 | `machine_routines.c:2614` 配置 `CNTKCTL_EL1.EVENTI` 事件流位，`wfe_timeout_init`（`:2592-2595`）使能事件流（后续 `machine_delay_until` 的 `wfe` 唤醒依赖它） |
| `:389-390` | `configure_misc_apple_boot_args();` / `configure_misc_apple_regs(true);` | 两者均为空函数 | `machine_routines_apple.c:51-62`。随后点亮 **band1 idx0** `raphael_arm_init_phase_bar(0)`（overnight `0007` 补丁 `:120`；注意此处用低 VA `bar_impl(1,0,0)`） |
| `:392-409` | `if (SecureDTLookupEntry(NULL, "/chosen", ...))` `platform_stall_panic_or_spin(...)` | `#if (DEVELOPMENT || DEBUG)` → **不成立** | RELEASE 下整段不编译；即使编译，还需 `xnu_platform_stall` 属性非 0 才自旋（`:399-405`） |
| `:412-441` | 选择 `PAGE_SHIFT_CONST`（`args->memSize > 1GB` → 16 KiB 页 `PAGE_MAX_SHIFT`），`page_shift_user32 = PAGE_MAX_SHIFT` | 无条件执行；`#ifdef APPLETYPHOON`（`:433-439`）→ **不成立** | `args` 此处已被重定向为 `&const_boot_args`（`:369`）。页大小选择只写全局变量 |
| `:442-447` | `#if HAS_ARM_FEAT_SME` `arm_sme_init(true)` | `HAS_ARM_FEAT_SME` 未定义 → **不成立** | `RAPHAEL.h` 无 SME 宏（且 `-mcpu=cortex-a76`） |
| `:449` | `ml_parse_cpu_topology();` | 无条件执行 | 解析 `cpus`/`cpumask`（`machine_routines.c:1131-1138`）并遍历 `/cpus`；默认 `num_cpus=8`（详见 §2.5）。随后点亮 **band1 idx1** `raphael_arm_init_phase_bar(1)`（overnight `0007` 补丁 `:128`） |
| `:452-465` | `master_cpu = ml_get_boot_cpu_number()`、`assert(master_cpu >= 0 && master_cpu <= ml_get_max_cpu_number())`、填 `BootCpuData`/`CpuDataEntries[master_cpu]` | 无条件执行 | `assert` 依赖 boot CPU 在拓扑中被正确识别（`machine_routines.c:1304` 还要求 `boot_cpu != NULL`，故 `cpus=0` 不可作为实验参数） |
| `:467-471` | `thread = thread_bootstrap();`、设 `thread->machine.CpuDatap` 与 `pcpu_data_base_and_cpu_number`、`machine_set_current_thread(thread);` | 无条件执行（`:471` **在 `arm_vm_init` 前**） | `machine_set_current_thread` 在 arm64 为汇编 `osfmk/arm64/cswitch.s:395-399`（`set_thread_registers` 后 `ret`），写当前线程寄存器，不访问外设 MMIO |
| `:479-480` | `thread->machine.preemption_count = 0;` `cpu_bootstrap();` | `cpu_bootstrap` 为**空函数** | `osfmk/arm64/cpu.c:310-312` `{}`；`:479` 将 preemption level 归零（在 `arm_vm_init` 前） |
| `:482` | `rtclock_early_init();` | 无条件执行（**在 `arm_vm_init` 前**） | `osfmk/arm/rtclock.c:85-103`：`PE_register_timebase_callback(timebase_callback)` 立即同步回调 `timebase_callback`（`pe_init.c:576-594`）。若 `gPEClockFrequencyInfo.timebase_frequency_hz` 为 0 或分母非法，会在 `rtclock.c:112-116` `panic("rtclock timebase_callback: invalid constant ...")`。当前 `adtlib.py:437` 已把 ADT `timebase-frequency` 改为 19200000 Hz，故 `numer=1000000000/19200000` 约分合法。`timebase_validation` 只在 `APPLE_ARM64_ARCH_FAMILY`（`rtclock.c:91`）下按芯片 A0 设置，RAPHAEL 保持 0 |
| `:484-485` | `kernel_debug_string_early("kernel_startup_bootstrap");` / `kernel_startup_bootstrap();` | 无条件执行 | `osfmk/kern/startup.c:262-285`：注册表排序后调用 `kernel_startup_initialize_upto(STARTUP_SUB_LOCKS)`（`startup.c:284`），即已完成 `TUNABLES(1)`、`TIMEOUTS(2)`、`LOCKS(3)`，`startup_phase` 变为 **3** |
| `:490` | `timer_call_init();` | 无条件执行（**在 `arm_vm_init` 前**） | `osfmk/kern/timer_call.c:264-268`：`timer_longterm_init()` + `timer_call_init_abstime()`（纯内存队列/时间基准初始化） |
| `:492` | `cpu_init();` | 无条件执行（**在 `arm_vm_init` 前**） | `osfmk/arm64/cpu.c:684-744`：`do_cpuid/do_mvfpid/do_cacheid/do_debugid`、`timer_call_queue_init`、填 `cpu_type/subtype`。不碰 GIC/PMGR MMIO |
| `:494` | `processor_bootstrap();` | 无条件执行（**在 `arm_vm_init` 前**） | `osfmk/kern/processor.c:237-289`：初始化锁、`pset0`、任务/线程队列，并在 `:288` `processor_init(master_processor, master_cpu, &pset0)` **只初始化 boot CPU**，不启动任何从核 |
| `:496-502` | 解析 `maxmem` boot-arg 或 `PE_get_default("hw.memsize")` 计算 `xmaxmem` | 无条件执行；缺省 `xmaxmem=0` | 纯软件参数解析 |
| `:504-526` | `wdt`/SCHED_HYGIENE_DEBUG 配置块 | `#if SCHED_HYGIENE_DEBUG` → RELEASE **不成立** | 见 §0.2 |
| `:528` | `nanoseconds_to_absolutetime(XCALL_ACK_TIMEOUT_NS, &xcall_ack_timeout_abstime);` | 无条件执行 | 依赖 `rtclock_early_init` 已设置的 `rtclock_timebase_const` |
| `:530-533` | `PE_parse_boot_argn("bpret", ...)` / `set_bp_ret()` | `#if HAS_BP_RET` → **不成立**（`RAPHAEL.h` 未定义） | 不编译 |
| `:535` | `PE_parse_boot_argn("immediate_NMI", ...)` | 无条件执行（boot-arg 缺省则不改值） | 只解析 boot-arg |
| `:537-539` | `__builtin_arm_wsr("pan", 1);` | `#if __ARM_PAN_AVAILABLE__` → **成立**（值为 1） | 只写 `PAN` 系统寄存器，SM8150 Cortex-A76/A55 支持 |
| `:550-563`（`core/0001` 改） | 读 `/chosen` `dram-base`/`dram-size`；缺失时回退 `args->physBase` 和 `memSizeActual ? memSizeActual : memSize` | `core/0001` 将原 panic 改为回退（补丁 `:458-477`） | 注意 `/chosen` 节点本身若缺失仍在 `arm_init.c:550-552` `panic`（`core/0001` 未改这一行；D22AP ADT 有 `/chosen`，实测存在） |
| `:566` | `arm_vm_init(xmaxmem, args);` | 无条件执行 | 之前插桩 overnight **band0 idx4** `bar_low(4)`（`0007` 补丁 `:136`）。`arm_vm_init` 内部把 TTBR0 切到 invalid 表并启高 VA（`arm_vm_init.c:2184-2187`），并调用过一次 `early_random()`（`arm_vm_init.c:1903`） |

### 1.3 **`arm_vm_init` 返回后**一直到 `raphael_kernel_bringup(args)` 调用点的完整真实语句序列

下表“补丁后行号”指 `core/0001`（无 overnight 插桩）应用后的相对位置说明（用 pinned 行号锚定即可；插桩点行号用 `core/0001 补丁:行号` 或 overnight `0007 补丁:行号` 标明）。

| 序号 / pinned 行号 | 语句或代码块 | `#if` 条件与 RAPHAEL 是否成立 | 色带覆盖（overnight `0007`） |
| --- | --- | --- | --- |
| P0 `:566` | `arm_vm_init(xmaxmem, args)` 返回 | 入口边界 | 紧后点亮 **band0 idx5** `raphael_arm_init_bar_io(5)`（`0007` 补丁 `:138`，用 `ml_io_map` 高 VA 写色带） |
| P1 `:568-570` | `if (debug_boot_arg) { patch_low_glo(); }` | 条件表达式 **`debug_boot_arg != 0`**。`debug_boot_arg` 是 `TUNABLE(unsigned int, debug_boot_arg, "debug", 0)`（`osfmk/kern/debug.c:357`），当前 `daily.toml`/`debug.toml` `bootargs=[]`（两文件 `:5`）下为 0 → 跳过 | 位于 `bar5` 与 `bar6` 之间，无专属色带 |
| P2 `:572-574` | `sleep_token_buffer_init();` | `#if __arm64__ && WITH_CLASSIC_S2R`：`WITH_CLASSIC_S2R` 未定义 → **不成立** | 同上（不执行） |
| P3 `:576` | `PE_consistent_debug_inherit();` | 无条件调用，忽略返回值（返回 `int`） | 内部逻辑见 §2.2：当前 D22AP ADT `/chosen` 的 `consistent-debug-root` 值为 `0`，在 `pe_consistent_debug.c:86-88` 直接 `return -1` |
| P4 `:579` | `const unsigned int serial_exists = serial_init();` | 无条件执行 | **`bar5` 亮、`bar6` 未亮窗口内**（overnight `0007` 补丁 `:143` 上下文，前面是 `:138` `bar_io(5)`） |
| P5 `:580` | `kernel_startup_initialize_upto(STARTUP_SUB_KPRINTF);` | 无条件执行，目标枚举 `STARTUP_SUB_KPRINTF = 4`（`osfmk/kern/startup.h:64`） | **仍在 `bar6` 之前**（`0007` 补丁 `:144`） |
| P6 `:581` | `kprintf("kprintf initialized\n");` | 无条件执行 | `kprintf` 执行完才点亮 **band0 idx6** `raphael_arm_init_bar_io(6)`（`0007` 补丁 `:146`）。**色带覆盖陷阱**：`bar6` 并不是紧跟 `kernel_startup_initialize_upto` 的锚点，P4/P5/P6 任一失败都表现为“只有 `bar5` 没有 `bar6`” |
| P7 `:583-613` | `serialmode = 0;` `if (PE_parse_boot_argn("serial", ...)) { ... serial_set_on_demand(on_demand); }` 与 `if (kern_feature_override(KF_SERIAL_OVRD)) serialmode = 0;` | `PE_parse_boot_argn("serial", ...)`（条件 **`serial` boot-arg 存在**，缺省为假 → 跳过 `:584-610` 整个块）；`kern_feature_override(KF_SERIAL_OVRD)` 无 feature override 时为假 → 跳过 | `bar6` 与 `bar7` 之间（纯软件/boot-arg 解析，仅 `:593` 的 `kprintf` 警告在特定 `serialmode` 位下才打印） |
| P8 `:616-620` | `if ((serialmode & SERIALMODE_OUTPUT) && serial_exists)` → `serial_console_enabled = true` / `switch_to_serial_console()` / `disableConsoleOutput = FALSE` | 条件表达式 **`(serialmode & SERIALMODE_OUTPUT) != 0 && serial_exists != 0`**。当前 ADT 下 `serial_exists == 0`（§2.2），故**恒不进入** | 同上 |
| P9 `:621` | `PE_create_console();` | 无条件执行 | `bar6`–`bar7` 之间。内部 `check_for_panic_log`（`pe_init.c:109-195`）与 `initialize_screen` 分支详见 §2.2 |
| P10 `:624` | `PE_init_printf(FALSE);` | 无条件执行 | `bar6`–`bar7` 之间；`vm_initialized=FALSE` 只设 `PE_putc = console_write_char`（`pexpert/gen/pe_gen.c:135-142`） |
| P11 `:627-629` | `dump_kva_space();` | `#if __arm64__` 成立，但内层 `#if DEBUG` → RELEASE **不成立** | 不编译 |
| P12 `:632` | `cpu_machine_idle_init(TRUE);` | 无条件执行 | `osfmk/arm64/cpu.c:1142` 起：解析 `jtag`/`wfi` 等 boot-arg、设置 `ResetHandlerData` 静态字段与 `start_cpu_paddr`；`MONITOR` 未定义而 `NO_MONITOR` 已定义，故 `:1204-1208` 不触发 `#error` 也不调 `monitor_call`；`WITH_CLASSIC_S2R=0` 跳过 `:1233-1247` 的 `sleepTokenBuffer` 检查 panic |
| P13 `:634` | `PE_init_platform(TRUE, &BootCpuData);` | 无条件执行；返回 `void`，无返回值可判 | 参数 `args` 是 `&BootCpuData`（非 NULL），进入 `pe_init.c:446-449` 分支：调 `pe_arm_init_interrupts` 与 `pe_arm_init_debug`（详见 §2.2 Top3）。**返回值 `pe_arm_init_interrupts` 被 `pe_init.c:447` 忽略** |
| P14 `:637-640` | `if (!cpu_config_correct) panic("The cpumask=N boot arg cannot be used together with cpus=N, and the boot CPU must be enabled");` | 条件表达式 **`cpu_config_correct == false`**。`cpu_config_correct` 仅在 `cpus` 与 `cpumask` **同时**给出（`machine_routines.c:1136-1138`）或 `cpumask` 禁掉 boot CPU（`:1159-1161`）时为 false。**单给 `cpus=1`（不带 `cpumask`）时保持 true，不 panic** | `bar6`–`bar7` 之间 |
| P15 `:642` | `ml_map_cpu_pio();` | `#if __arm64__` 成立 → 执行 | 遍历 `topology_info.num_cpus`（默认 8，`cpus=1` 为 1）与 `num_clusters` 做 `ml_io_map`（`machine_routines.c:1332-1352`），详见 §2.5 |
| P16 `:645` | `configure_late_apple_regs(true);` | 内层 `#if APPLE_ARM64_ARCH_FAMILY`（`:644`）→ **不成立**（RAPHAEL 未定义该宏，函数本体也未编译） | 跳过 |
| P17 `:650` | `cpu_timebase_init(TRUE);` | 无条件执行 | `osfmk/arm64/cpu.c:953-992`：设置 `cdp` 时间基准回调指针（从已被覆盖为 `empty_funcs` 的 `rtclock_timebase_func` 取值）、`from_boot` 分支 `:986` 调 `ml_set_reset_time(ml_get_hwclock())`（只读 `CNTVCT_EL0`，`machine_routines.c:2372-2393`）并写 `cpu_base_timebase`（`cpu.c:989-991`） |
| P18 `:652-655` | `kptimer_curcpu_up();` | `#if KPERF` → **RAPHAEL RELEASE 成立（KPERF=1）** | `osfmk/kperf/kptimer.c:570-593`：断言中断关闭（成立）；`kperf_status` 初值非 `KPERF_SAMPLING_ON` → 调 `kptimer_stop_cpu`（`:541-548`），`kptimer.g_ntimers` 初值 0 故循环 0 次，只调软件 `running_timer_cancel`，不访问 MMIO/IPI。风险低 |
| P19 `:657` | `PE_init_cpu();` | 无条件执行 | `pexpert/arm/hwtrace/hwtrace.c:469-478`：RELEASE 跳过 `bootarg_stop_clocks` 调试分支，唯一实质动作是 `:477` 调 `pe_init_fiq()`，而 RAPHAEL 下它是**空函数**（`pe_fiq.c:173-176`）→ 本步自身立即返回，但 GICv3 完全未初始化 |
| P20 `:658` | `fiq_context_init(TRUE);` | 无条件执行（`enable_fiq` 参数标了 `__unused`） | `machine_routines.c:2584-2589`：断言中断关闭 → 调 `_enable_virtual_timer()`（`:2571-2581`）写 `CNTV_CTL_EL0` 使能且未屏蔽，写 `CNTP_CTL_EL0` IMASK。详见 §2.2 Top2 |
| P21 `:661-663` | `pal_hib_init();` | `#if HIBERNATION` → RAPHAEL **不成立** | 不编译 |
| P22 `:672,676` | `__stack_chk_guard = (unsigned long)early_random();` 和 `__stack_chk_guard &= ~(0xFFULL << 8);` | 无条件执行（`core/0001` 保留了 `:676` 上下文，见补丁 `:487`） | `early_random` 已在 `arm_vm_init`（`arm_vm_init.c:1903`）完成首次 `early_random_init`（`osfmk/prng/prng_random.c:256-281,322-335`），此处仅做 `ccdrbg_generate`（失败才在 `prng_random.c:358-360` panic）。纯软件，低风险。之后插 overnight **band0 idx7** `raphael_arm_init_bar_io(7)`（`0007` 补丁 `:154`） |
| P23 补丁 `:494`（pinned `:677` 前） | `int bringup_status = raphael_kernel_bringup(args);` | 无条件执行；实参 `args` = `&const_boot_args` | `bar_io(7)` 已在其前点亮（`0007` 补丁 `:154-155`）。若返回 `bringup_status != 0`，补丁 `:495-496` 立即 `panic` |
| P24 `:677`（边界外参考） | `machine_startup(args);` | `raphael_kernel_bringup` 返回 0 才执行 | `machine_routines.c:506-523`：`machine_conf()` 后调 `kernel_bootstrap()`（`osfmk/kern/startup.c:424` 起，永不返回） |

### 1.4 `arm_init` 参数与 `PE_init_platform` 返回值的真实影响

1. **`arm_init` 的 `args` 指针在 `:369` 已被改写**：`arm_init.c:368-369` 执行 `const_boot_args = *args; BootArgs = args = &const_boot_args;`，因此 `:566` 的 `arm_vm_init(xmaxmem, args)` 与 `:494`（补丁行）的 `raphael_kernel_bringup(args)` 收到的都是 **`&const_boot_args`**（内核 `__const` 段内的拷贝），不是 loader 原始指针。拷贝之后 loader 原始内存若被复用不影响这两个函数。
2. **`PE_init_platform` 返回类型是 `void`**（`pexpert/arm/pe_init.c:412`），`arm_init` 两处调用（`:382`、`:634`）都没有返回值可判断，也不会因它“返回失败”走分支。
   - `PE_init_platform(FALSE, args)`（`:382`）内部 `PE_state.bootArgs = boot_args_ptr`（`pe_init.c:422`）把后续 `PE_parse_boot_argn` 的 `CommandLine` 来源固定为 `&const_boot_args.CommandLine`（读取函数 `PE_boot_args` 在 `pexpert/arm/pe_bootargs.c:8-12` 返回 `PE_state.bootArgs->CommandLine`）。
   - `PE_init_platform(TRUE, &BootCpuData)`（`:634`）内部 `args != NULL` 但 `vm_initialized == TRUE`：`pe_init.c:419-437` 的 `PE_state` 重建和 `:451-533` 的 `!vm_initialized` 块都跳过，只执行 `:447-448` `pe_arm_init_interrupts(args)` 与 `pe_arm_init_debug(args)`，两者返回值均被忽略。`pe_arm_init_interrupts` 内部的失败返回 0（`pe_identify_machine.c:239`）**不会**让 `arm_init` 走失败路径，而是静默继续后续 `arm_init` 语句。
3. 后段实际受参数/boot-arg/DT 属性控制的显式条件表达式汇总：
   - `debug_boot_arg != 0`（`:568`）
   - `serial_exists != 0`（`:616` 子条件，源自 `serial_init` 返回值）
   - `(serialmode & SERIALMODE_OUTPUT) != 0`（`:616` 子条件）、`serialmode` 其它位判断（`:587-601`）
   - `kern_feature_override(KF_SERIAL_OVRD)`（`:611`）
   - `cpu_config_correct == false`（`:638`）
   - `bringup_status != 0`（`core/0001 补丁:495`，决定 `raphael_kernel_bringup` 返回后是否立即 panic）

### 1.5 现有色带覆盖图（以及它看不到的盲区）

当前 overnight 插桩在 `arm_vm_init` 前后与 bringup 前后的锚点如下（`0007` 补丁行号已逐一核对）：

- **band1 idx0**：`configure_misc_apple_regs(true)` 之后、`ml_parse_cpu_topology` 之前（`0007` 补丁 `:120`）——在 `arm_vm_init` 之前。
- **band1 idx1**：`ml_parse_cpu_topology()` 之后（`0007` 补丁 `:128`）——在 `arm_vm_init` 之前。
- **band0 idx4**：`arm_vm_init` 调用之前（`0007` 补丁 `:136`）——低 VA 写色带。
- **band0 idx5**：`arm_vm_init` 返回之后（`0007` 补丁 `:138`）——覆盖 P0 完成。
- **盲区 A（`bar5` 亮、`bar6` 不亮）**：覆盖 P1（`debug_boot_arg`/`patch_low_glo`）、P3（`PE_consistent_debug_inherit`）、P4（`serial_init`）、P5（`kernel_startup_initialize_upto(STARTUP_SUB_KPRINTF)`）以及 **P6 `kprintf` 本身**。因为 `bar6` 插在 `kprintf` 之后（`0007` 补丁 `:144-146`），`kprintf` 若卡死同样没有 `bar6`。
- **band0 idx6**：`kprintf` 之后（`0007` 补丁 `:146`）——覆盖 P6 完成。
- **盲区 B（`bar6` 亮、`bar7` 不亮）**：覆盖 P7–P22，即 `serialmode` 处理、`PE_create_console`、`PE_init_printf`、`cpu_machine_idle_init`、`PE_init_platform(TRUE, &BootCpuData)`、`cpu_config_correct` 检查、`ml_map_cpu_pio`、`cpu_timebase_init`、`kptimer_curcpu_up`、`PE_init_cpu`/`pe_init_fiq`、`fiq_context_init`、栈保护 `early_random`。
- **band0 idx7**：`raphael_kernel_bringup` 调用紧前（`0007` 补丁 `:154`）——覆盖 P22 完成，证明即将进入 bringup。
- **进入 `raphael_kernel_bringup` 之后**：不再由 band0 色带观测，改由模块自带的 ABL splash 整屏阶段色与失败红条观测（`drivers/board/raphael/bringup/src/raphael_bringup.c:192-193,267,304,321,340`，枚举与 RGB 颜色定义见 `drivers/common/early-stage/include/raphael_early_stage.h:83-90,102-106`）：
  - `XNU_BOOT_ARGS` 蓝 `0x0000FF`（enum 6）：boot_args 校验通过（也会覆盖 bringup 之前 arm_init 入口写过的蓝，幂等）。
  - `XNU_CLOCK_RPMH` 品红 `0xFF00FF`（enum 7）：clock-rpmh init 完成。
  - `XNU_PLATFORM` 橙 `0xFF8000`（enum 8）：platform/SPMI init 完成。
  - `XNU_CPU` 紫 `0x8000FF`（enum 9）：PSCI/cpu + CPUSS 时钟完成。
  - `XNU_READY` 青 `0x008080`（enum 10）：`raphael_bringup_init` 全部完成（`ready=1`）。
  - 任何步骤失败由 `bringup_fail`（`raphael_bringup.c:80-86`）在保留的最后阶段色顶部画红色 failure band（`raphael_early_stage.h:28-33,91-93`），随后 `core/0001` panic；注意 panic 默认路径在早启无串口/无 panic 缓冲条件下**不会把 panic 文本显示到屏幕**（`docs/early-console-options-analysis.md:160-175`），因此观测应以**最后阶段色 + 红条 + band0 白色检查条**为准，不能等屏幕出现 panic 字符串。

---

## 2. `arm_vm_init` 后各函数不可返回 / 早卡风险分级（含前段易混函数归类）

### 2.1 `STARTUP_SUB_*` 枚举值与阶段门控归属

`osfmk/kern/startup.h:58-82` 是连续枚举（`uint32_t`），数值为：

| 枚举名 | 数值 | 来源行 | 在 RAPHAEL 启动链中的执行位置 |
| --- | --- | --- | --- |
| `STARTUP_SUB_NONE` | 0 | `startup.h:59` | 初值 |
| `STARTUP_SUB_TUNABLES` | 1 | `startup.h:61` | `arm_vm_init` 之前（`arm_init.c:485` → `startup.c:284`） |
| `STARTUP_SUB_TIMEOUTS` | 2 | `startup.h:62` | 同上 |
| `STARTUP_SUB_LOCKS` | 3 | `startup.h:63` | 同上；`arm_vm_init` 返回时 `startup_phase == 3` |
| `STARTUP_SUB_KPRINTF` | 4 | `startup.h:64` | **`arm_vm_init` 之后** `arm_init.c:580` 首次初始化 |
| `STARTUP_SUB_PMAP_STEAL` | 5 | `startup.h:66` | `kernel_bootstrap` 内（`machine_startup` 之后，晚于 bringup） |
| `STARTUP_SUB_KMEM` | 6 | `startup.h:67` | 同上；`io_map` 在 `startup_phase >= 6` 时切到 `kmem_alloc`（`io_map.c:101,119-130`） |
| `STARTUP_SUB_ZALLOC` | 7 | `startup.h:68` | `kernel_bootstrap` 内 |
| `STARTUP_SUB_KTRACE` | 8 | `startup.h:69` | `kernel_bootstrap` 内 |
| `STARTUP_SUB_PERCPU` | 9 | `startup.h:70` | `kernel_bootstrap` 内 |
| `STARTUP_SUB_EVENT` | 10 | `startup.h:71` | `kernel_bootstrap` 内 |
| `STARTUP_SUB_CODESIGNING` | 11 | `startup.h:73` | `kernel_bootstrap` 内 |
| `STARTUP_SUB_OSLOG` | 12 | `startup.h:74` | `kernel_bootstrap` 内（`startup.c:453` 调 `kernel_startup_initialize_upto(STARTUP_SUB_OSLOG)`） |
| `STARTUP_SUB_MACH_IPC` | 13 | `startup.h:75` | `startup.c:499` |
| `STARTUP_SUB_THREAD_CALL` | 14 | `startup.h:76` | `kernel_bootstrap` 后续阶段 |
| `STARTUP_SUB_SYSCTL` | 15 | `startup.h:77` | `startup.c:691` |
| `STARTUP_SUB_EXCLAVES` | 16 | `startup.h:78` | 若存在对应 hook；在 `startup.c:691` 与 `:717` 之间执行 |
| `STARTUP_SUB_EARLY_BOOT` | 17 | `startup.h:79` | `startup.c:717`（`PE_init_iokit` `:708` 之后），紧接 `:723` `spllo()` 开中断 |

`kernel_startup_initialize_upto` 函数体（`osfmk/kern/startup.c:397-421`）逐行行为：

1. `:401` `assert(startup_phase < upto);` —— **强断言**：若调用前 `startup_phase >= upto`（例如重复调用同一 upto，或 `startup_phase` 被错误推进），立即 assert/panic。
2. `:403-413` `while (cur < startup_entries_end && cur->subsystem <= upto)`：把执行游标 `startup_entry_cur` 推进到 `upto`，对每个 hook 执行 `startup_phase = cur->subsystem - 1`（`:409`）→ `kernel_startup_log`（`:410`，KPRINTF 阶段因 `startup_phase` 尚小于 KPRINTF 不打印调试 kprintf）→ `cur->func(cur->arg)`（`:411`）→ `startup_entry_cur = ++cur`（`:412`）。**任何 hook 内部卡死/panic 都会停在循环内，且此时 `startup_phase` 被刻意设为 `subsystem - 1`**。
3. `:420` `startup_phase = upto;` —— 全部 hook 完成后才更新 `startup_phase`。
   - 在 `arm_init.c:580` 时，`upto = STARTUP_SUB_KPRINTF = 4`：由于 `kernel_startup_bootstrap` 已把游标推到 `LOCKS(3)` 末尾，循环只会运行 **`subsystem == 4` 的 hook**。全 pinned arm64 树中 `STARTUP(KPRINTF, ...)` 只有一个：`pexpert/arm/pe_kprintf.c:72` 的 `STARTUP(KPRINTF, STARTUP_RANK_FIRST, PE_init_kprintf)`（另一处 `pe_kprintf.c:96` 属于 `pexpert/i386`）。
   - 之后到 `raphael_kernel_bringup` 全程，`startup_phase` 保持 **4（`STARTUP_SUB_KPRINTF`）**，严格小于 `STARTUP_SUB_KMEM`（6）。这直接保证了 bringup 中 `ml_io_map` 走 `io_map.c:101-115` 的 `virtual_space_start` + `pmap_map_bd` 早期映射路径（与 `raphael_xnu_glue.c:11-13` 注释和 `docs/early-console-options-analysis.md:44-49` 一致）。

### 2.2 `arm_vm_init` 后各关键函数风险评级与硬件/全局表依赖

| 函数（pinned 位置与 `arm_init` 行号） | 风险 | 访问的硬件 / 全局表 / 条件失败机制 |
| --- | --- | --- |
| `patch_low_glo`（`arm_init.c:569` 内 `debug_boot_arg != 0` 才调） | **低**（当前配置不执行） | `debug_boot_arg` 默认 0（`debug.c:357`）；仅在非 0 时修补低全局区映射。若未来加 `debug=` boot-arg 需重评 |
| `PE_consistent_debug_inherit`（`arm_init.c:576` → `pexpert/arm/pe_consistent_debug.c:74-91`） | **低**（当前 ADT 实测值下） | 读 `/chosen` `consistent-debug-root`（`:81-84`）。本地只读解析 D22AP ADT 证实该属性存在但 8 字节 u64 LE 值为 **`0x0`**，故在 `:86-88` `if (root_pointer == 0) return -1;` 提前返回，**不调用** `ml_map_high_window`，返回值也被 `arm_init.c:576` 丢弃。若未来 ADT 写入非 0 指针，则会 `ml_map_high_window`（`machine_routines.c:1831-1836` → `pmap_map_high_window_bd` `pmap.c:2022`）映射任意 PA，后续 `consistent_debug_allocate_entry`（`pe_consistent_debug.c:42-50`）会按其中 `num_records` 遍历写记录，属潜在内存破坏（标条件中风险） |
| `serial_init`（`arm_init.c:579` → `pexpert/arm/pe_serial.c:808-922`；还在 `PE_init_kprintf` `pe_kprintf.c:61` 第二次调用） | **中**（当前 D22AP ADT 下实际安全返回 0，但含 4 处无条件 panic 路径） | 首次调用 `uart_initted` 初值 false（`:820` 不进入），`soc_base = pe_arm_get_soc_base_phys()`（`:834`）返回 D22AP `/arm-io` `ranges` 第 2 个 u64 = `0x200000000`（`pe_identify_machine.c:170-179`，T-M1-PRE-04 已核实），非 0 不走 `:836-839` 早退。查 `/defaults`：`:847-849` **若节点不存在直接 `panic("Unable to find the 'defaults' devicetree node.")`**。本地只读解析证实 D22AP ADT **`/defaults` 节点存在且无 `serial-device` 属性**（也不含 `uart` 配置），因此 `:867-869` 返回 **0**，不执行 `:874-894` 的 phandle 查找 panic（`:875`）、`compatible` 缺失 panic（`:880`）或未知串口驱动 panic（`:894`），也不执行 `apple_uart_setup` 触碰 Apple UART MMIO。注意 `:868` 早退**不置 `uart_initted=true`**，故第二次调用（`pe_kprintf.c:61`）重复相同 DT 遍历后同样返回 0——幂等但多一次遍历。风险只在 ADT 改动引入 `serial-device` 时兑现（`:875,880,894` panic 或写非本机串口 MMIO） |
| `kernel_startup_initialize_upto(STARTUP_SUB_KPRINTF)`（`arm_init.c:580` → `osfmk/kern/startup.c:397-421`，含 `PE_init_kprintf` `pe_kprintf.c:59-70`） | **中**（条件 assert/串口 panic + 色带盲区，非 GIC 依赖） | 前置状态：`startup_phase == STARTUP_SUB_LOCKS (3)`（由 `arm_init.c:485` → `startup.c:284` 设置），故 `:401` `assert(startup_phase < upto)`（3 < 4）成立。唯一执行的 hook 是 `PE_init_kprintf`（`pe_kprintf.c:59-72`）：再次调 `serial_init`（如上返回 0）后设 `PE_kputc = console_write_unbuffered`（`:69`）。`PE_init_kprintf_config` 在 `STARTUP_SUB_TUNABLES` 阶段已跑（`pe_kprintf.c:37-38` 断言 `PE_state.initialized`，早已为 true），其中 `:41` `debug_boot_arg & DB_KPRT` 仅影响 `disable_serial_output`。本步**不访问 GIC/PMGR**，但失败点全落在 `bar5`–`bar6` 盲区内 |
| `kprintf("kprintf initialized\n")`（`arm_init.c:581`）与后续 `printf` 路径 | **低**（安全丢弃文本，不卡硬件） | 无串口时 `PE_kputc = console_write_unbuffered`（`osfmk/console/serial_console.c:609-616`）→ `_cnputc`（`:252-264`）→ `cons_ops[cons_ops_index].putc`。`cons_ops` 表为 `serial_putc_options` 或 `vcputc_options`（`:122-129`）。`switch_to_serial_console`（`osfmk/console/serial_general.c:114-124`）在 `serial_console_enabled == false` 时**不切换索引**；`vcputc_options`（`osfmk/console/video_console.c:1231-1245`）检查 `gc_initialized && gc_enabled`，而 `gc_enabled` 初值 **`FALSE`**（`video_console.c:124`），且 `kPETextMode` 分支不调用 `gc_enable`（`:2940-2942`），故为空操作。`console_io_allowed`（`serial_console.c:167-178`）只在 `startup_phase >= STARTUP_SUB_EARLY_BOOT (17)` 且中断关闭时 panic——当前 `startup_phase == 4`，不会触发 |
| `PE_create_console`（`arm_init.c:621` → `pe_init.c:537-550`） | **中低**（含 DT 条件分支；当前 ADT 无 VRAM 写入） | ① `check_for_panic_log()`（`pe_init.c:109-195`）：RAPHAEL 未定义 `PLATFORM_PANIC_LOG_PADDR` → `:137` 查 `pram`（本地实测 D22AP ADT **`pram` 节点存在**）→ 读 `pram` `reg`（`:141`）→ `:145-150` 查 `/chosen` `embedded-panic-log-size`：实测 base ADT `/chosen` **没有该属性**（iBoot 运行时才添加，`boot/integrate.py` 也不写入），故在 `:149-151` **提前 return**，`gPanicBase` 保持 0，不执行 `:153-194` 的 `ml_io_map_wcomb` 和 `bzero`。若未来注入 `embedded-panic-log-size` 而未核对 `pram` `reg` 物理地址合法性，`bzero` 会写错物理内存（条件风险）。② 随后 `:545` 判 `PE_state.video.v_display`：`boot/darwin/src/darwin_xnu.c:145` 对 `boot_args` 整体清零且不填 `Video`，故 `v_display=0`（`pe_init.c:435`），走 `kPETextMode`（`pe_init.c:548`）→ `initialize_screen`（`video_console.c:2797`）在 `v_baseAddr=0` 时走 `:2854-2860` “No video” 分支（置 `v_depth=0`、`gc_acquired=TRUE` 等），再调 `gc_initialize`（`:2920-2929`）→ `vc_initialize`（`video_console.c:2783`），最后 `:2940-2942` `kPETextMode` 分支只置 `gc_graphics_boot=FALSE`。全程无显示 MMIO 写入 |
| `PE_init_printf(FALSE)`（`arm_init.c:624` → `pexpert/gen/pe_gen.c:135-142`） | **低** | `!vm_initialized` 分支只赋 `PE_putc = console_write_char`（`:138`），不调 `vcattach()`（`vcattach` 只在 `TRUE` 分支 `:140` 调用） |
| `cpu_machine_idle_init(TRUE)`（`arm_init.c:632` → `osfmk/arm64/cpu.c:1142` 起） | **低-中** | 写 `idle_enable`/`idle_proximate_*` 静态变量与 `ResetHandlerData.assist_reset_handler = 0`、`ResetHandlerData.cpu_data_entries = ml_static_vtop(...)`（`:1200-1201`）；`NO_MONITOR=1` 使 `:1204-1208` 不执行 `monitor_call` 也不触发 `#error`。读 `/chosen` `effective-production-status-ap`（`:1211-1220`，本地实测 D22AP `chosen` 含此属性，`size==4` 时只改局部变量 `production`）；`!production` 分支的 `coresight_debug_enabled` 在 `#if defined(APPLE_ARM64_ARCH_FAMILY)` 内（`:1222-1225`），RAPHAEL 不编译。`start_cpu_paddr` 静态换算（`:1228`）。无中断开启、无 GIC MMIO |
| **Top3：`PE_init_platform(TRUE, &BootCpuData)`**（`arm_init.c:634` → `pexpert/arm/pe_init.c:412-449`） | **中**（不直接 MMIO 读写 `gPicBase`/`gTimerBase`，但写入错误全局映射与空 timer ops，埋下后续雷） | 进入 `pe_init.c:446-449` 调：① `pe_arm_init_interrupts`（`pe_identify_machine.c:232-244`）：`args != NULL` 调 `pe_arm_map_interrupt_controller`（`:190-229`），`soc_phys` 为 `0x200000000`，`SecureDTFindEntry("interrupt-controller","master")` 命中 D22AP `/arm-io/aic`（`docs/gic-timer-route-analysis.md:40`），`:209` 令 `gPicBase = ml_io_map(soc_phys + *reg_prop, *(reg_prop+1))` 映射到 **`0x232100000`（Apple AIC 假地址，非 SM8150 GICD `0x17a00000`）**；`device_type="timer"` 命中 `/arm-io/aic-timebase` 映射 `gTimerBase` 到 **`0x232108000`**（`:217-220`，见 `docs/gic-timer-route-analysis.md:41`）。两者都是 `ml_io_map` 页表写入（早期 `io_map.c:101-115` 分支），本身成功返回非零 VA（不碰真实 MMIO），故 `pe_arm_map_interrupt_controller` 返回 1（`:228`），即使返回 0 其返回值也被 `pe_init.c:447` 丢弃。随后 `pe_arm_init_timer`（`:247-274`）在 `__arm64__` 下**无条件把 `tbd_funcs` 改为 `empty_funcs = {NULL, NULL, NULL}`**（`:254-255,264`），并调 `ml_init_timebase(args, ...)`（`:270`）——因 `args == &BootCpuData` 且原 `tbd_fiq_handler` 为 NULL，`machine_routines.c:1000-1004` 把 **`rtclock_timebase_func` 设为全 NULL**（`tbd_get_decrementer`/`tbd_set_decrementer` 后续在 `ml_set_decrementer` 有 NULL 判断回退 `CNTV_TVAL_EL0`，见 `machine_routines.c:2349-2353`，`cpu_timebase_init` 只是拷贝指针，故本段不因 NULL 立即 fault）。`gPicBase`/`gTimerBase` 除 `pe_identify_machine.c` 内赋值外无其它读取者（`docs/gic-timer-route-analysis.md:42`）。② `pe_arm_init_debug`（`hwtrace.c:498-563`）：`gSocPhys != 0`，RELEASE 跳过 `:516-526`；本地实测 D22AP ADT **存在** `/arm-io/cpu-debug-interface`（`device_type` 匹配 `:528`），但该节点的属性名列表（本地只读核对）为 `['cpu_halt', 'device_type', 'AAPL,phandle', 'enable_alt_trace', 'enable_trace', 'light-em-up', 'trace_halt', 'name']`，**不含 `reg` 属性**，因此 `:530` `SecureDTGetProperty(entryP, "reg", ...)` 返回非 `kSuccess`，`:531` 的 `ml_init_arm_debug_interface`（`machine_routines.c:1734-1740`）与 `ml_io_map` **根本不执行**，`cpu_debug_interface_map` 保持初值 0；RELEASE 下 `PE_arm_debug_panic_hook` 为 NULL（`hwtrace.c:464-466`），故 `:562` 仅置 `debug_and_trace_initialized = true` 后返回。综合：本步对 `pe_arm_init_debug` 部分几乎纯软件无副作用，但 `pe_arm_init_interrupts` 部分把 `gPicBase`/`gTimerBase` 映射到 Apple AIC 假地址、将 `rtclock_timebase_func` 覆盖为全 NULL 的 `empty_funcs` 且忽略中断映射返回值，为后续 timer/FIQ 路径留下错误全局状态，故列 Top3（中风险，状态污染源） |
| `cpu_config_correct` panic 检查（`arm_init.c:638-640`） | **中（仅配置错误时）/ 低（正常单 `cpus`）** | `cpu_config_correct == false` 时无条件 panic。`cpus=1` 单参数不触发；`cpus` 与 `cpumask` 同给才触发（`machine_routines.c:1136-1138`）。无硬件访问 |
| `ml_map_cpu_pio`（`arm_init.c:642` → `machine_routines.c:1332` 起） | **低-中** | 循环上界 `topology_info.num_cpus`（`machine_routines.c:1336`）：默认 8 时对 `cpu_IMPL_pa`/`coresight_pa`/`cpu_UTTDBG_pa` 非零项调 `ml_io_map`（`:1338-1344`）。`ml_parse_cpu_topology` 用 `ml_read_reg_range` 填这些 PA（`:1198-1200`），后者要求属性长度恰为 16 字节（`2 * sizeof(uint64_t)`，`:1045`）并取原始 `prop[0]` 作 PA（`:1049`，**不加** `gSocPhys`）。本地只读 ADT 属性名核对证实 D22AP `cpu0`–`cpu5` **都带 `cpu-impl-reg` 和 `coresight-reg`**（`cpu6`/`cpu7` 由 `adtlib.py:406-421` 克隆时已删除这些键），因此默认 8 核下会对 cpu0..5 各做 2 次 `ml_io_map`（外加 cluster `acc_IMPL_pa` 循环 `:1347` 起），而 `cpus=1` 只做 cpu0 的映射。`ml_io_map` 早期分支只写页表并把 `virtual_space_start` 递增 `round_page(size)`（`io_map.c:105-115`），不解引用 MMIO，但若 Apple 属性长度很大会消耗早期 VM 地址窗口；映射出的错误 `cpu_IMPL_regs` 在后续 `cpu.c`/`configure_coresight_registers` 路径可能被解引用（`arm_init.c:645` 的 `configure_late_apple_regs` 已因无 `APPLE_ARM64_ARCH_FAMILY` 裁掉，不在 `arm_init` 内读它） |
| `cpu_timebase_init(TRUE)`（`arm_init.c:650` → `osfmk/arm64/cpu.c:953-992`） | **低** | 写 `cdp->cpu_*` 软件字段，读 `ml_get_hwclock()`（`CNTVCT_EL0` 系统寄存器，`machine_routines.c:2372-2393`），`ml_set_reset_time` 只在 `HAS_CONTINUOUS_HWCLOCK` 下写变量（`machine_routines_common.c:1244-1249`），`cpu_base_timebase` 在 `cpu.c:991` 更新供后续 `ml_get_timebase`（`machine_routines.c:2396-2409`）使用。依赖 `CNTVCT_EL0` 可读（`arm_vm_init` 已用过 `early_random` 读时基） |
| `kptimer_curcpu_up`（`arm_init.c:654`，`KPERF=1` → `osfmk/kperf/kptimer.c:570-593`） | **低** | 见 P18：无 MMIO，无 IPI，纯软件 `running_timer_cancel` |
| `PE_init_cpu` → `pe_init_fiq`（`arm_init.c:657` → `hwtrace.c:469-478` → `pe_fiq.c:173-176`） | **本步执行：低；对后续中断链后果：高（GIC 完全未配置）** | `pe_init_fiq` 是空函数，因此不会执行 `pe_fiq.c:81-170` 的 `/arm-io/gic` 查找 panic 或 GICD/GICR 写入（注意：若仅定义 `HAS_GIC_V3=1` 而不改 DT/宏，才会在 `/arm-io/gic` 缺失 `:83` panic 或把 `soc_phys=0x200000000` 加到 `reg` 上映射错地址，见 `docs/gic-timer-route-analysis.md:66-80`——所以**不能**靠只加 `HAS_GIC_V3` 宏推进）。现状是 GICD/GICR 从未初始化，为下一步 `fiq_context_init` 打开定时器中断却无路由提供前提 |
| **Top2：`fiq_context_init(TRUE)`**（`arm_init.c:658` → `machine_routines.c:2584-2589`） | **高（隐患引爆点）；单步立即卡死概率低** | `:2587` 断言中断关闭（当前成立）→ `:2588` 调 `_enable_virtual_timer()`（`:2571-2581`）：`:2575` 写 `KERNEL_TIMEBASE("CNTV_CTL_EL0") = CNTV_CTL_EL0_ENABLE`（`CNTV_CTL_EL0_ENABLE = 1<<0` 见 `osfmk/arm64/proc_reg.h:2164`，IMASK bit1 为 0），即**硬件开启并去屏蔽架构虚拟定时器中断**（同时 `:2577` 屏蔽物理定时器 `CNTP_CTL_EL0`）。在 `arm_init` 剩余语句与 `raphael_kernel_bringup` 内 `DAIF` 仍屏蔽，因此 CPU 不会立即响应 FIQ/IRQ，本函数**会正常返回**（所以 `bar7` 仍能点亮）。但它打开了一个在 SM8150 上对应 **PPI INTID 19**（SM8150 arch timer virtual PPI cell 3 → 16+3=19，`docs/gic-timer-route-analysis.md:107-112`）而 GICv3 完全未使能/未路由、且 `rtclock_timebase_func` 已被 `empty_funcs` 清成 NULL 的中断源：一旦 `kernel_bootstrap` 到 `startup.c:723` `spllo()` 放开中断、或中途有路径打开 DAIF，就可能立即遭遇定时器中断挂起/未认领中断或 handler 空指针类故障，且 GICv3 CPU interface（`ICC_IGRPEN0_EL1` 等）未配置。因此它是 `arm_vm_init` 后段**最危险的硬件定时器动作**（高风险隐患，不是 `arm_init` 内自旋点） |
| `early_random` 栈保护（`arm_init.c:672-676`） | **低** | DRBG 已初始化，纯内存 SHA256-HMAC DRBG；仅 `ccdrbg_generate` 返回错误时 panic（`prng_random.c:357-360`） |
| **Top1：`raphael_kernel_bringup(args)`**（`core/0001 补丁:494-497`；定义 `drivers/board/raphael/bringup/src/raphael_xnu_glue.c:55-64`） | **高** | 见 §3 完整内部取证：集中执行未真机验证的 GCC/RPMh RSC/TCS、SPMI v5 PMIC 寄存器 MMIO、PMIC PON/RTC 读写、`smc #0` ATF PSCI 调用与 CPUSS 时钟使能；所有延时走 `delay()` → `machine_delay_until` 的 `WFE` 循环（`osfmk/arm/rtclock.c:519-529`），非零返回直接触发 `core/0001` `panic`（无串口/panic 文本通道） |

### 2.3 任务卡点名但**在 `arm_vm_init` 之前**的函数归类核对（避免误排入后段卡点）

| 函数 | pinned `arm_init` 调用行 | 定义与真实行为摘要 | 相对 `arm_vm_init` 位置 |
| --- | --- | --- | --- |
| `ml_parse_cpu_topology` | `:449` | `machine_routines.c:1121-1310`：解析 `cpus`/`cpumask`、`reg`、`state`、`cluster-type` 等，得出 `topology_info.num_cpus`（默认 8） | **之前**（band1 idx1 覆盖） |
| `machine_set_current_thread` | `:471` | `osfmk/arm64/cswitch.s:395-399`：`set_thread_registers` 汇编宏写当前线程机器上下文寄存器后 `ret` | **之前**（无 `phase_bar(2)` 插桩） |
| `cpu_bootstrap` | `:480` | `osfmk/arm64/cpu.c:310-312` 空函数体 | **之前** |
| `rtclock_early_init` | `:482` | `osfmk/arm/rtclock.c:85-103`：注册并立即回调 `timebase_callback`，用 `gPEClockFrequencyInfo.timebase_frequency_hz` 设 `rtclock_timebase_const`（`:112-142`）；分母/频率比非法在 `:114` panic | **之前**（依赖 `/cpus` `timebase-frequency`，`adtlib.py:437` 已保证非 0） |
| `timer_call_init` | `:490` | `osfmk/kern/timer_call.c:264-268`：长周期队列与时间基准初始化，纯内存操作 | **之前** |
| `cpu_init` | `:492` | `osfmk/arm64/cpu.c:684-744`：CPU 特性/缓存/debug ID 探测与 `rtclock_timer` 队列初始化；未知 `arm_arch` 在 `:726` panic（SM8150 Cortex-A76/A55 报 ARMv8，正常分支） | **之前** |
| `processor_bootstrap` | `:494` | `osfmk/kern/processor.c:237-289`：只初始化 `master_processor` 与 boot pset/队列；`__AMP__` 分支（`:246-279`）在 `__AMP__` 未定义时裁掉 | **之前**；**不在此处拉起从核** |

补充：这些前段函数在 `arm_init` 中均**早于 `arm_vm_init`（:566）**，如果它们在真机卡住，现象应是 `band1 idx1` 不亮（或在 `ml_parse_cpu_topology` 前 `band1 idx0` 亮而 idx1 不亮），而不是 `bar5` 亮后的后段卡点。当前任务卡引用的 overnight `0007` 补丁只实际插了 band1 idx0/1（`0007` 补丁 `:120,128`），`phase_bar(2..7)` 仅存在于该补丁第 6 行的历史描述文本中，不能当作当前已有插桩。

### 2.4 `num_cpus = 8` 默认值与 SMP 从核路径交叉核对（含为什么 `cpus=1` 有效及边界）

1. **默认 `num_cpus = 8` 的来源**：
   - `ml_parse_cpu_topology` 的 `cpu_boot_arg` 默认 `MAX_CPUS = 8`（`machine_routines.c:1125`，`core/0001 补丁:867`）。
   - `boot/adt/adtlib.py:380-448` 的 `_apply_cpu_facts` 按 `board.toml` `core_count = 8`（`boards/raphael/board.toml:1249`）把 `/cpus` 补齐为 `cpu0`..`cpu7`，并设置 `cpu0` `state="running"`、`cpu1..7` `state="waiting"`（`adtlib.py:443`；`reg` 取 `mpidrs[index]`，`:439`）。
   - `ml_is_boot_cpu`（`machine_routines.c:1055-1068`）只把 `state` 为 `"running"` 视为 boot CPU，`"waiting"` **不会被跳过**：循环在 `:1177` `num_cpus >= cpu_boot_arg` 才 break，`:1183` `cpu->cpu_id = topology_info.num_cpus++`，故默认 `topology_info.num_cpus == 8`（与 `docs/psci-smp-xnu-wiring-analysis.md:198-201` 结论一致）。同时 `assert(topology_info.boot_cpu != NULL)`（`:1304`）说明 `cpus=0` 会导致启动断言失败，**实验只用 `cpus >= 1`**。
2. **在 `arm_init` 内（到 `raphael_kernel_bringup` 为止）SMP 从核真实行为——不会被 `num_cpus=8` 自动拉起**：
   - `processor_bootstrap`（`arm_init.c:494`，在 `arm_vm_init` **前**）只初始化 `master_processor`（`processor.c:288`）。
   - arm64 全树 `ml_processor_register`（`machine_routines.c:1576`）唯一的内核内调用者是 `AppleARMSMP.cpp:201`，而 `AppleARMSMP.cpp` 主体被 `#if USE_APPLEARMSMP`（`AppleARMSMP.cpp:53`）整体编译为空（`docs/psci-smp-xnu-wiring-analysis.md:16,20,138`）。`IOCPUInitialize`（`iokit/Kernel/IOCPU.cpp:70-86`）只初始化锁和空数组，不注册 CPU。
   - 因此，在当前 RAPHAEL **未额外接线 SMP 的基线**下，`arm_init` 后段（`arm_vm_init`→`raphael_kernel_bringup`）**不存在 `num_cpus=8` 触发 `processor_start`/`processor_boot`/`PE_cpu_start` 拉起 7 个从核的代码路径**。这一点对任务卡提问中“`processor_bootstrap`/`processor_start` 拉起从核”的预想做了源码纠正。
   - 若后续通过实施卡补上 SMP 注册（按 `docs/psci-smp-xnu-wiring-analysis.md:275` 建议调 `ml_processor_register`），则 `ml_processor_register` 在 `#if !USE_APPLEARMSMP` 分支（`machine_routines.c:1719-1728`）内部 `:1727` 直接调 `processor_boot(processor)` → `processor_dostartup` → 从核入口创建与 `cpu_start`（`osfmk/arm64/cpu.c:880-949`），并在 `cpu.c:946` 调 `PE_cpu_start_internal(cpu_data_ptr->cpu_id, ...)`。在非 `AppleARMSMP` 现状下，`IOCPU.cpp:101-107` 把整数 `target` 强转为 `IOCPU *targetCPU` 后调虚函数 `targetCPU->startCPU(...)`，立即读地址 `0x1`（或其它小整数逻辑 id）处的 vtable → **data abort**（`docs/psci-smp-xnu-wiring-analysis.md:19,137`）。此外跨核 IPI 若落到无 `HAS_IPI` 的 `ml_cpu_signal`（`machine_routines.c:248-255`）会 `panic("Platform does not support ACC Fast IPI")`。另外 `processor_wait_for_start` 若被调用在未 `processor_boot` 的 processor 上会 `panic("processor_boot() missing for cpu %d")`（`osfmk/kern/processor.c:850-854`）。
3. **`num_cpus` 在 `arm_vm_init` 后仍然实际影响的路径（`cpus=1` 的有效作用点）**：
   - **确定在 `arm_init` 后段生效的循环**：`ml_map_cpu_pio` 在 `machine_routines.c:1336` 以 `i < topology_info.num_cpus` 循环映射每个 CPU 的 `cpu_IMPL`/`coresight`/`cpu_UTTDBG` 窗口（§2.2 已核实 D22AP `cpu0..5` 有 `cpu-impl-reg`/`coresight-reg`）。`cpus=1` 把循环次数从 8（其中 6 次实际有 PA 映射）压到 1（仅 cpu0），直接减少早期 `virtual_space_start` 页表映射窗口数量，排除因 D22AP 错误 `cpu-impl-reg` 窗口过大/属性异常引起的映射异常变量。
   - **在 `kernel_bootstrap`/IOKit（bringup 之后）生效的拓扑循环**：凡以 `topology_info.num_cpus`、`ml_get_cpu_count()` 或遍历 `cpus[]` 拓扑为界的后段代码，在 `cpus=1` 下只看到 1 核。配合未来 SMP 接线时，`cpus=1` 让 `smp_secondary_start` 直接跳过（本仓模型测试的 `smp_secondary_start` 节点就是这样建模：`cpus == 1` 时不要求 `FEATURE_SMP`），避免触发 `IOCPU.cpp:101-107` 指针误用和 `ml_cpu_signal` panic。
   - **能力边界（不能夸大 `cpus=1`）**：`cpus=1` **不能**修复 `pe_init_fiq` 空实现与 `fiq_context_init` 开启未路由虚拟定时器中断的问题（`fiq_context_init` 在 cpu0 上无条件执行，`arm_init.c:658`），**也不能**修复 `raphael_kernel_bringup` 内部 RPMh RSC/TCS、SPMI PMIC、`smc #0` PSCI 或 `delay()`/`WFE` 的任何问题。它是**隔离拓扑/从核计数单一变量**的手段，不是 GIC/timer/bringup 卡点的通用解。

### 2.5 `cpus=1` 与 loader / FDT(ADT) / `boot_args` 的传递配合（只读核对，未修改）

1. **XNU 侧解析链**：
   - `cpus=1` 由 `PE_parse_boot_argn("cpus", &cpu_boot_arg, sizeof(cpu_boot_arg))` 解析（`machine_routines.c:1131`）。
   - `PE_parse_boot_argn` 最终读 `PE_boot_args()` 返回的字符串（`pexpert/arm/pe_bootargs.c:8-12`），即 `PE_state.bootArgs->CommandLine`。`PE_state.bootArgs` 在 `PE_init_platform(FALSE, args)` 中设为 `args`（`pe_init.c:422`），而 `args` 已是 `&const_boot_args`（`arm_init.c:369`）。`const_boot_args` 是 loader 原始 `boot_args` 的逐字节拷贝（`arm_init.c:368`），因此 **`CommandLine` 内联数组（偏移 108，`boot/darwin/tests/test_darwin.c:1591` 核实 `offsetof(CommandLine)==108`）就是传递通道**，不需要改 FDT 节点，也不是从 Linux FDT `/chosen/bootargs` 直接读。
   - ADT（Apple Device Tree，经 `args->deviceTreeP` 传入，`pe_init.c:423`）的 `/cpus` 节点在 `arm_init.c:449` 被 `ml_parse_cpu_topology` 读取：`cpus=1` 在 `:1177` break，只保留第一个加入的节点（boot CPU `cpu0`），**不需要改 ADT 的 CPU `state` 属性**（尤其不能把其它核提前改成 `"running"`，`ml_is_boot_cpu` 会在 `:1271` assert `boot_cpu == NULL` 失败，`docs/psci-smp-xnu-wiring-analysis.md:300` 已警示）。同时确认 profile 不附带 `cpumask`，否则 `:1136-1138` 置 `cpu_config_correct=false` 并在 `arm_init.c:638-640` panic。
2. **本仓从 profile/manifest 到 `CommandLine` 的生成链（精确行号）**：
   - profile 中的 `bootargs` 列表项**只是 boot-arg 名**（例如 `"cpus"`，不能写成 `"cpus=1"` 当 key）：`boot/darwin/config.py:80-107` 读取各 `kernel/subsystems/*/manifest.toml` 的 `[[boot_args]]` 建 `registry[name]`，`boot/darwin/config.py:259-265` 校验 profile `bootargs` 中每个名字必须存在于 registry，否则报 `is not registered in any subsystem manifest`；`config.py:266-271` 还限制 `daily` profile 只能引用 `kind == "daily"` 的项；`config.py:272` 生成 token：`arg if entry["default"] == "" else f"{arg}={entry['default']}"`——因此 **`name = "cpus"`、`default = "1"` 才会生成字符串 `cpus=1`**（若 `default=""` 只会生成裸 flag `cpus`，`PE_parse_boot_argn` 对裸 flag 默认给整数 1，但本报告以显式 `cpus=1` 为准并核对 `default="1"`）。
   - 当前事实：`boards/profiles/daily.toml:5` 与 `boards/profiles/debug.toml:5` 的 `bootargs = []` 均为空；全部子系统 manifest 当前没有 `cpus` 的 `[[boot_args]]` 项（`core-kernel` 仅有 `raphael_recovery`，`kernel/subsystems/core-kernel/manifest.toml:24-25`）。因此**只改 `debug.toml` 加 `"cpus"` 而不先在 manifest 注册 `cpus` 会在构建期被 `config.py:262-264` 拒绝**。本卡不改它们，仅给出提案。
   - 固定 profile 选择与组装：`boot/integrate.py:3985` 的 `--profile` 参数（以及 `:358-373` `_resolve_profile_bootargs_config` 生成 `darwin_config.h`）决定镜像中嵌入的 profile 名；stage0 从载荷偏移 40/44/48 读出 `request_version/kind/profile`（`boot/stage0/src/stage0.c:136-138,256-259`），构造 `context->request` 并按 `next_entry` ABI 传给 stage1（`:337`）；`raphael_device_stage1`（`boot/device/src/device_main.c:167-168,184-186`）透传 `request` 到 `boot/device/src/device_plan.c:392-409` 调用 `raphael_darwin_xnu_prepare_fixed` → `boot/darwin/src/darwin.c:322-347` `darwin_resolve_fixed_profile` 按 `request->profile` 名字选中 `debug`（或 `daily`）profile → `darwin.c:715-717` `darwin_assemble_checked` 组装规范空格分隔 bootargs → `boot/darwin/src/darwin_xnu.c:145-155` 清零并填充 `boot_args`，`:154-155` `darwin_xnu_copy(out_prepared->boot_args.CommandLine, canonical, copy_bytes)` 把 `cpus=1` 写入内联 `CommandLine`（容量上限 1023 字符 + NUL，见 `darwin_xnu.c:134` 与 `darwin.c` 上限检查）。
   - **哪一层传入最安全**：只读复用 XNU 原生 `cpus` boot-arg（非自定义开关，符合 `AGENTS.md` 规则 3，也与 `docs/psci-smp-xnu-wiring-analysis.md:302-306` 一致），在 **`debug` profile 层**注入最安全：`cpus` 登记为 `kind = "debug-only"`（或仓规允许的 `diagnostic-temp`，仅限 RAM-only 验证）与 `default = "1"`，仅在 `boards/profiles/debug.toml` `bootargs` 引用，**绝不放进 `daily`**（`config.py:266-271` 会强制拦截非 `daily` kind）。镜像选择 `debug` profile 通过构建参数 `--profile debug`（`boot/integrate.py:3985`）+ RAM-only `fastboot boot` 完成，不改默认 daily 链、不写闪存。

---

## 3. `raphael_kernel_bringup` 内部顺序、返回码与外部依赖

### 3.1 入口与胶水（`drivers/board/raphael/bringup/src/raphael_xnu_glue.c`）

`raphael_kernel_bringup` 定义在 `drivers/board/raphael/bringup/src/raphael_xnu_glue.c:55-64`（结构 `args` 类型为模块镜像的 `struct raphael_xnu_boot_args *`，与 `boot_args` ABI 对齐由 T-M1-18 锁定，见模块 `README.md` 与 `raphael_bringup.h`）。

- `:59-62` 填 4 个回调：
  - `ops.ctx = NULL`
  - `ops.map_mmio = xnu_map_mmio`（`:27-43`：检查 `out != NULL && size != 0`，调外部 `ml_io_map(phys, size)`（`extern` 声明在 `:24`），映射为 0 返回 1，否则写 `*out` 返回 0）
  - `ops.delay_us = xnu_delay_us`（`:45-53`：若 `microseconds > 0x7fffffff` 返回 1，否则调 XNU `delay((int)microseconds)`（`:51`，`extern` 在 `:25`）并返回 0）
  - `ops.psci_call = sm8150_cpu_smc_call`（真实 arm64 `smc #0` conduit）
- `:63` `return (int)raphael_bringup_init(&ops, args);` —— 原样透传编排函数枚举返回码。

**`delay()` 的真实硬件/时间依赖（bringup 最大共性风险）**：
- XNU `delay` 在 `osfmk/kern/clock.c:1632-1636` 调 `delay_for_interval(usec, NSEC_PER_USEC)`（`clock.c:1605-1614`），后者算 `abstime` 后调 `_clock_delay_until_deadline`（`clock.c:1563-1568` → `:1579-1602`）。
- 在 `arm_init` 内硬件中断关闭（`ml_get_interrupts_enabled() == FALSE`），满足 `clock.c:1584-1587` 条件 → **必定走自旋分支 `machine_delay_until(interval, deadline)`**，不会走 `thread_block`。
- `machine_delay_until`（`osfmk/arm/rtclock.c:519-529`）循环体为：`do { __builtin_arm_wfe(); now = mach_absolute_time(); } while (now < deadline);`。
  - 每次迭代执行 **`WFE`**（睡眠等待事件，而非纯忙等）：依赖 `arm_init.c:386-387` 已开启的 CNTKCTL event stream（或中断事件）唤醒。若事件流间隔与预期不符或永不产生事件，`WFE` 可能长时间睡眠。
  - 循环退出依赖 `mach_absolute_time()`（`osfmk/arm/rtclock.c:166`）随 `ml_get_timebase()`（读 `CNTVCT_EL0`，`machine_routines.c:2372-2409`）推进，换算常数 `rtclock_timebase_const` 来自 `timebase_callback`（`rtclock.c:136-141`，频率取 `gPEClockFrequencyInfo.timebase_frequency_hz`，即 ADT 注入的 19.2 MHz）。
  - 若 SM8150 本机 `CNTVCT_EL0` 不走表或频率与 19.2 MHz 不符，则所有 `delay_us` 都会变成**永久 WFE 循环（卡死无超时）或时间严重偏长/偏短**（`CNTFRQ`/CNTVCT 实际走表情况在 bringup 前未真机闭环验证，列 open-item，但 `arm_vm_init` 与 `early_random` 的 nonce 读取已证明单次读寄存器不 fault）。

### 3.2 `raphael_bringup_init` 按源码顺序的每一步与失败语义（`drivers/board/raphael/bringup/src/raphael_bringup.c:157-342`）

统一失败出口 `bringup_fail(status, message)`（`:80-86`）：先调 `bringup_stage_fail()`（`:73-78` → `raphael_early_stage_fail` 画顶部红色失败条，保留上一阶段底色），再 `raphael_kernel_log_emit(RAPHAEL_KERNEL_LOG_ERROR, message)` 写内核日志 ring（`:84`），返回非零 `status`。**函数内部没有任何 panic、没有重试、没有 fallback**（`:9` 注释与 README 一致）；但它一旦返回非零，调用它的 `core/0001` 在补丁 `:495-496` **立即 `panic`**。日志 ring 此时**没有外部 transport sink**：`core-kernel` manifest `limits`（`kernel/subsystems/core-kernel/manifest.toml:29`）和 `usb` manifest `limits`（`kernel/subsystems/usb/manifest.toml:23`）明确内核日志 USB CDC-ECM/UDP 5140 sink 在 `bsd_init` 阶段才绑定（T-M1-30），且 `raphael_bringup_init` 开头 `:181` 还调用 `raphael_kernel_log_reset()`（`drivers/common/kernel-log/src/raphael_kernel_log.c:24-43`）清空 ring 并复位 `sink_registered=0`（`:34`）——所以 bringup 失败日志在串口/USB 未起前**读不到**，真机外部判据只能靠屏幕底色/红条与 band0 色带。

| 顺序 / 代码行 | 步骤与动作 | 返回码 / 失败处理 | 本仓 manifest 成熟度（只读 `status`/`limits`） | RAPHAEL 风险分级 |
| --- | --- | --- | --- | --- |
| 0 `:175-181` | 清 `bringup_state.ready=0`、清 boot_args 拷贝、`raphael_kernel_log_reset()` | 无返回值 | `core-kernel` `status = "porting"`（`manifest.toml:3`） | **低**（纯内存） |
| 1 `:182-191` | `ops`/`map_mmio`/`delay_us`/`psci_call` 非空检查 → `raphael_boot_args_validate(args)`（实现 `:88-144`） | ops 无效返 `RAPHAEL_BRINGUP_ERR_INVALID_ARGUMENT`；args 无效返 `ERR_BOOT_ARGS` 或 `ERR_INVALID_ARGUMENT`，经 `bringup_fail` 后返回 | `core-kernel` `porting`（ABI 镜像在 host/CI 测过） | **低-中**：校验失败会 panic（非硬件问题，属 ABI/链参数错）。校验内容：`Revision==2`、`Version==2`（`:100-103`）、`virtBase/physBase/memSize` 非零且不溢出（`:104-113`）、`topOfKernelData` 落在 `[physBase, physBase+memSize]`（`:114-117`）、`memSizeActual==0 || >= memSize`（`:118-121`）、`deviceTreeP` 落在 `[virtBase, virt_end)` 且 `deviceTreeLength` 不越界（`:122-133`）、`CommandLine` 1024 字节内有 NUL（`:134-142`）。全部满足当前 DarwinLoader 参数 |
| 2 `:192-195` | `bringup_stage_open(ops)` 映射 ABL splash 帧缓冲 `RAPHAEL_EARLY_FB_BASE`（`:48-64`）→ 写 `XNU_BOOT_ARGS`（蓝）与 `"bringup: boot_args accepted"` 日志 | **best-effort**：映射失败或 `fb_open` 非 OK 仅 `return`（`:55-62`），`bringup_stage_fb_ready=0`，后续 `bringup_stage_show`/`fail` 空转（`:67-77`），**不影响 bringup 继续与返回码** | `core-kernel` `porting`（屏幕色标在 retry-7/9 已见色带行为，见 manifest `limits`） | **低**：`ml_io_map` 早期映射 + 已知 ABL splash 区域写色，失败自动降级为不写屏 |
| 3 `:197-241` | 连续 7 次 `bringup_map_region`（`:146-155`）映射：GCC `0x100000`、RPMh RSC drv 窗口（`:203-206`）、RPMh cmd-db（`:212`）、SPMI core / chnls / obsrvr / cnfg（`:218,224,230,236`） | 任一 `map_mmio` 非 0 或返回 NULL → `RAPHAEL_BRINGUP_ERR_MAP` 立即返回 | `platform`/`core-kernel` `porting` | **低-中**：`startup_phase==4 < KMEM` 走 `io_map.c:101-115` 纯页表映射（每次只递增 `virtual_space_start`），只检查 VA 非 0，不验证物理设备存在，因此硬件地址错误**不会在这里被发现**而是推迟到后面的 MMIO 读写 |
| 4 `:243-267` | clock-rpmh：`sm8150_clock_rpmh_hw_bind`（`:254-259`）→ `sm8150_clock_rpmh_init`（`:260-264`） | bind 非 OK 或 init 非 `SM8150_CLOCK_RPMH_OK` → `RAPHAEL_BRINGUP_ERR_CLOCK` 返回；成功写 `XNU_CLOCK_RPMH`（品红）与 `"clock-rpmh init ok"` 日志 | `platform` `status = "porting"`（`kernel/subsystems/platform/manifest.toml:3`），`limits` 在 `:27`：RPMh RSC/TCS 版本/完成、cmd-db `xo.lvl`、GCC halt/rate 均未在 raphael 真机验证；RPMh 轮询用 10 s 上限（无 RSC IRQ） | **中高**：映射区后的第一批 GCC/RSC MMIO 读写（cmd-db 解析、RSC 探测/TCS 配置）；内部 `clock_delay`（`drivers/soc/sm8150/clock-rpmh/src/sm8150_clock_rpmh.c:607-614`）调用 `delay_us` → `WFE` 循环；TCS/RPMh 若不应答可在寄存器有界轮询内超时返回（→ 非零 → `core/0001` panic），也可能在 `delay_us` 的 `WFE` 上长期卡住 |
| 5 `:269-304` | platform/SPMI：`sm8150_spmi_arb_init`（`:283-287`）→ `sm8150_platform_backend_init`（`:288-292`）→ 触发回调绑定与检查（`:293-297`）→ `platform_init`（`:298-301`） | SPMI arb init 非 `SM8150_SPMI_ARB_OK`、backend bind 非 0、trigger 为 NULL 或 `platform_init != PLATFORM_OK` → 统一 `RAPHAEL_BRINGUP_ERR_PLATFORM` 返回；成功写 `XNU_PLATFORM`（橙）与日志 | `platform` `porting`（`manifest.toml:3`），`limits`（`:27`）与 `next_action`（`:26`）：SPMI arbiter v5 版本/APID map、PON revision/RTC 编码与行为均未真机验证 | **高**：① `sm8150_spmi_arb_init`（`sm8150_platform_backend.c:39-115`）读 SPMI 版本/特性寄存器（`spmi_read_checked` 状态轮询每次循环调 `delay_us(1)`，`:253`），若版本不在 `[V5_MIN, V7_MIN)` 返 `ERR_UNSUPPORTED`（`:98-104`）、APID 数为 0 或超限返 `ERR_CONFIG`（`:111-114`）；② `platform_init`（`drivers/soc/sm8150/platform/src/sm8150_platform.c:153-194`）用 `platform_spmi_raw_read` 读 PON `REV2`（`:171-178`）并 `platform_update_bits` 打开 RTC enable 位（`:184-191`）——**真实写 PMIC 寄存器**。SPMI 每次状态位轮询间隔都调 `xnu_delay_us`（1 µs → `delay(1)` → `WFE` 循环，SPMI backend 允许的最大延时在 `platform_backend.c:417` 传 `max_us`）。若 SPMI 时钟/GPIO/arbiter 映射不对、状态位卡住或 `CNTVCT`/`WFE` 异常，这里就会**在轮询里永久自旋（不出现红条）**，或轮询耗尽返回非零（画红条后由 XNU panic） |
| 6 `:306-321` | CPU：`sm8150_cpu_backend_init`（`:306-310`）→ `sm8150_cpu_init`（`:311-314`）→ `sm8150_cpu_prepare_clocks`（`:315-318`） | 分别返回 `RAPHAEL_BRINGUP_ERR_CPU`、`RAPHAEL_BRINGUP_ERR_CPU`（psci init）与 `RAPHAEL_BRINGUP_ERR_CPUSS_CLOCK`；成功写 `XNU_CPU`（紫）与日志 | `cpu` `status = "porting"`（`kernel/subsystems/cpu/manifest.toml:3`），`limits`（`:19`）/`next_action`（`:18`）：`smc #0` conduit 与 ATF PSCI VERSION/CPU_ON 行为均未真机验证；无二级核启动胶线（本步也不启动从核） | **高**：① `sm8150_cpu_init`（`drivers/soc/sm8150/cpu/src/sm8150_cpu.c:141-170`）在 `:154` 执行真实 **`smc #0` PSCI_VERSION**（进入 EL3 ATF），若 ATF SMC 未响应或陷入不可返回路径，XNU 侧无超时机制；若返回版本 `< 0.2` 在 `:163-164` 返回 `SM8150_CPU_ERR_PSCI_VERSION` → `core/0001` panic。② `sm8150_cpu_prepare_clocks`（`sm8150_cpu.c:262-282`）依次使能 3 个 CPUSS GCC 时钟 `GCC_CPUSS_DVM_BUS`、`GCC_CPUSS_GNOC`、`GCC_CPUSS_RBCPR`（`:265-269`）调 `sm8150_clock_enable`（GCC halt 位有界轮询 `SM8150_CLOCK_BRANCH_HALT_COUNT`，`sm8150_clock_rpmh.c:670`，失败返 `SM8150_CPU_ERR_CLOCK` → `ERR_CPUSS_CLOCK` → panic）。这些时钟影响 CPU 总线/调试访问，错误时钟配置存在系统不稳定风险 |
| 7 `:322-340` | WDT 守卫检查与条件解除：映射 `SM8150_RAM_GUARD_WDT_BASE`（`:322-327`）→ 读 `*wdt_en`（`:331`），若 enable 位置位则写 disable（`:332`）→ 置 `ready=1`、写 `XNU_READY`（青）并返回 `RAPHAEL_BRINGUP_OK`（0）（`:337-341`） | 映射失败返 `RAPHAEL_BRINGUP_ERR_MAP`；读/写 WDT 本身不检查额外状态位，最后恒返回 0 | `platform` `porting`（`manifest.toml:27` limits 明确 RAM guard watchdog 仅接入显式 guard 构建，bringup 只在 `WDT_EN` 置位时 disarm，硬件行为待验证） | **中**：对 watchdog MMIO 做一次读和条件写；地址/窗口错可能 fault（映射本身仍会成功），写错寄存器会影响看门狗状态 |

### 3.3 GIC 未就绪与 UFS GDSC 未上电对本函数的真实影响（澄清两个常见混淆）

1. **GIC 未就绪对 `raphael_kernel_bringup` 的影响：基本解耦（这也是模型中 bringup `needs_gic=False`、`needs_timer=True` 的依据）**。
   - `raphael_bringup_init` 内部所有外设访问都是 **MMIO 轮询**（RPMh RSC/TCS 无 IRQ handler、SPMI 1000×1 µs 状态轮询无 IRQ、SMC 同步调用），模块 README `Sources and limits` 明确“Both are boot-time single-threaded / no interrupt controller support”。它**不调用 `pe_init_fiq`、不注册中断 handler、不开 `DAIF`**，因此 GICv3 未初始化不会直接导致它失败或返回非零。
   - 但 GIC/timer 缺失会在它**之前**埋下雷（§2.2 Top2 `fiq_context_init` 已打开 vtimer 中断源），并在它**之后**进入 `kernel_bootstrap`/`PE_init_iokit`/`IOCPU`/`spllo` 时爆发（GIC 无路由、无 IPI、`HAS_IPI` panic 或 timer PPI 不匹配）。
2. **UFS GDSC 未上电对 `raphael_kernel_bringup` 的影响：完全不在本函数内发生，失败点在后面的 `bsd_init` 根挂载**。
   - 全文件核对 `drivers/board/raphael/bringup/src/raphael_bringup.c` 与 `raphael_xnu_glue.c`：没有任何 UFS 初始化或 UFS clock vote 调用（与 T-M1-PRE-06 `docs/ufs-init-sequence-analysis.md` §1.1 结论一致，该文也指出 UFS 9 个控制器时钟列表在 `sm8150_ufs.c:53-63` 的 `ufs_clock_sequence`，而 bringup 的 `sm8150_cpu_prepare_clocks` 只碰 3 个 CPUSS 时钟，`sm8150_cpu.c:265-269`）。
   - UFS 根挂载在 **`machine_startup` → `kernel_bootstrap` → `bsd_init`（`bsd/kern/bsd_init.c:482`）** 中由 `core/0003` 补丁调用：`kernel/patches/xnu-11215.81.4/core/0003-bind-read-only-ufs-root-to-hfs-mount.patch:298-299` 先 `inittodr(0)`，随后 `:308-312` 调 `raphael_kernel_mount_root()`，**非零返回直接 `panic("raphael: failed to mount read-only HFS+ root (status %d): ...")`**（`:310-312`）。
   - USB glue（日志 transport）由 `core/0004` 提前到 `inittodr` 和根挂载之前启动：`core/0004` 补丁 `:65-71` `raphael_kernel_usb_start()` 非零仅 `printf` 警告**不 panic**，并在 `:80` 根挂载后写阶段标记——即设计上 USB/UDP 5140 日志先于 UFS root mount 就绪，好把 bringup 阶段日志冲刷出去（前提是前面 `kernel_bootstrap`/`net_init` 和 USB GDSC/PHY 本身能跑通）。
   - T-M1-PRE-06 关于 UFS 上电缺口的具体结论（`docs/ufs-init-sequence-analysis.md:39,56,178,247-249`）：真实根路径 `root_state.hw.power_on` 在 `sm8150_ufs_root.c:181` 被硬编码为 `NULL`，`:631-634` 的可选 `power_on` 分支从不执行；`PHY` 供电 `regulator_bulk_enable("vdda-phy","vdda-pll")` 不在 `ufs_phy_init_sequence` 内；GCC `UFS_PHY_GDSC`（`gdscr` 偏移 `0x77004`）既无打开逻辑也无只读检查逻辑（`docs/ufs-init-sequence-analysis.md:244-248`）；**真机进入 UFS init 前 PHY GDSC 是 ON 还是 OFF 为 open-item**（ABL 可能遗留开启，但无真机读回证据，`:249`）。
   - 因此因果链是：**UFS GDSC 未上电不会让 `arm_init` 内的 `raphael_kernel_bringup` 失败（它根本不到 UFS），而会让 `bsd_init` 中 `raphael_kernel_mount_root` 返回非零并触发 `core/0003` 的 panic**。反过来，`raphael_kernel_bringup` 内任何非零返回都走 `core/0001` 补丁 `:495-496` 的 panic，失败阶段在 `machine_startup` 之前，此时 USB/UDP 5140 日志 sink 尚未建立，观测只能依赖色带、阶段底色与失败红条（或 T-M1-33 异常故障页）。

### 3.4 `raphael_kernel_bringup` 返回之后到 `IOKit`/`bsd_init` 的边界风险（超出本卡主时间线，作风险延续参考）

`raphael_kernel_bringup` 成功返回后，`arm_init` 只剩 `machine_startup(args)`（pinned `arm_init.c:677`，`osfmk/arm64/machine_routines.c:506-523`），进入 `kernel_bootstrap`（`osfmk/kern/startup.c:424` 起）：

- `vm_mem_bootstrap`（`startup.c:437`）、`kernel_startup_initialize_upto(STARTUP_SUB_OSLOG)`（`:453`）等阶段推进到 `STARTUP_SUB_KMEM(6)` 后，`ml_io_map` 切到 `kmem_alloc`/`pmap_map` 分支（`osfmk/arm/io_map.c:119-131`），此时堆分配器/zalloc/VM map 与预取中断状态相互耦合。
- `clock_init`（`startup.c:518`）、`machine_init`（`:512` → `osfmk/arm/machine_routines_common.c:1451-1461`：`clock_config()` 与 `debug_log_init()`，后者在 `gPanicBase==0` 时只打错误日志并返回，`docs/early-console-options-analysis.md:154-161`）。
- `PE_init_iokit`（`startup.c:708` → `pexpert/arm/pe_init.c:251` 起，`:380-381` `InitIOKit`/`ConfigureIOKit`）：开始 IOKit 平台专家与设备匹配，会碰到 D22AP ADT 里的 Apple `/arm-io/pmgr`、`aic`、CPU/IOCPU 节点（D22AP `/arm-io` 子节点含 `pmgr`/`aic`/`wdt` 等已由本地属性名核对确认存在）。`IOCPU.cpp` 非 `AppleARMSMP` 分支由 `IOStartIOKit.cpp:96` 调 `IOCPUInitialize`（`docs/psci-smp-xnu-wiring-analysis.md:16,20`），虽不立即启动从核，但平台 PMGR/中断匹配对非 Apple SM8150 硬件是未验证黑盒（`core-kernel` limits 也警告 `arm_init/PE_init_iokit` 失败前**没有日志 transport**）。
- `STARTUP_SUB_EARLY_BOOT` 初始化与 `spllo()` 开中断：`startup.c:711` 断言 `ml_get_interrupts_enabled() == FALSE`，`:717` `kernel_startup_initialize_upto(STARTUP_SUB_EARLY_BOOT)`，`:723` `spllo()` 打开中断——这是 Top2 `fiq_context_init` 留下的未路由虚拟定时器中断首次可能真正投递的时刻。
- 随后 `bsd_init`（`bsd/kern/bsd_init.c:482`）：先 `core/0004` USB glue（`:65-71`），再 `inittodr`（`:73-74`），再 `core/0003` UFS root mount（`:310-312` 非零 panic），其中 `kernel_startup_initialize_upto` 的 `THREAD_CALL` 等阶段由 `startup.c:643` 等位置驱动。这里已越过本卡主边界，但在模型测试中以 `machine_startup_boundary`、`smp_secondary_start`、`early_boot_preempt`、`ufs_root_mount` 节点表达依赖门，保证阶梯提案延伸到后段时可同一套模型推理。

---

## 4. 最小单变量推进阶梯提案（纯文本，本卡不实施任何改动）

总原则：每级只改**一个**变量；全部为 **RAM-only**（`fastboot boot` 临时启动，遵守 `tools/device` 全局锁与 `PRE-MORTEM` 规则，不刷闪存、不改 GPT/overlay）；`daily` 默认配置保持不动；每级判据失败即停止进入下一级，不用“重试+多参数连改”掩盖根因。

### L1：基线复测（不改任何源码/参数）——用现有色带确认 `arm_vm_init` 后第一停点

- **唯一配置**：当前默认启动参数（不传 `cpus`、`cpumask`、`serial`、`debug`），内核含 overnight `0007` 色带插桩（或主控选定的等价只读观测构建）+ 本仓 `core/0001`。
- **验证假设**：`arm_vm_init` 能返回并点亮 `band0 idx5`，`raphael_kernel_bringup` 是否开始执行可由 `band0 idx7` 与 splash 阶段色判断。
- **观测判据**（外部相机/目视，不依赖串口/UDP）：
  - `bar5` 不亮（`bar4`/`arm_vm_init` 内色带停住）：卡点仍在 `arm_vm_init` 内，不属于本报告后段窗口，转回 `arm_vm_init` 专项（不在本卡 L2 继续盲试）。
  - `bar5` 亮、`bar6` 不亮：停在 §1.5 盲区 A（`debug_boot_arg`/`PE_consistent_debug_inherit`/`serial_init`/`kernel_startup_initialize_upto(STARTUP_SUB_KPRINTF)`/`kprintf` 五行区间）。
  - `bar6` 亮、`bar7` 不亮：停在盲区 B（`PE_create_console` 到 `fiq_context_init`/栈保护区间）；重点怀疑 `PE_init_platform(TRUE)`、`ml_map_cpu_pio` 或映射/固件断言。
  - `bar7` 亮：已进入 `raphael_kernel_bringup`。随后看 splash 整屏阶段色与失败红条定位模块内步骤：
    - 停在蓝（`XNU_BOOT_ARGS`）无品红、无红条：卡在第 3 步 GCC/RSC/cmd-db 映射后或第 4 步 `clock-rpmh` 内部（`delay_us`/`WFE` 或 RSC 轮询）；
    - 品红（`XNU_CLOCK_RPMH`）后停住：卡在第 5 步 SPMI arbiter / `platform_init`（重点怀疑 SPMI 状态轮询的 `delay_us(1)` WFE 循环）；
    - 橙（`XNU_PLATFORM`）后停住：卡在第 6 步 `smc #0` PSCI_VERSION 或 CPUSS GCC 时钟（`smc #0` 挂死无超时）；
    - 红条 + 某一阶段底色：对应步骤已返回非零并由 `core/0001` panic（红条直接给出失败步骤所在区间：品红未出+红条在蓝底=clock 失败；橙未出+红条在品红底=platform/SPMI 失败；紫未出+红条在橙底=CPU/PSCI 失败；紫底+红条=WDT 映射失败）。
- **风险与停止条件**：无源码变量风险；若出现 T-M1-33 白底故障页（黑/白 12x20 编码格）立即停止并记录向量/ESR/ELR/FAR（用 `tools/decode-stage-fault.py` 离线解码）；若长时间无变化且触发看门狗复位，记录复位前最后稳定颜色，不连续盲刷。

### L2：单变量加 `cpus=1` boot-arg（仅当 L1 卡在 `ml_map_cpu_pio` 或需先剥离拓扑/后续 SMP 计数变量时）

- **唯一变量**：在 `debug` profile 的 bootargs 中**单独**加入 `cpus=1`（其余参数、色带插桩、内核镜像其它代码完全不变）。绝不同时加 `cpumask`，也不同时改 GIC/timer 代码。
- **传入方式（最安全层，均为提案）**：
  1. 在负责 boot 参数的子系统 `manifest.toml` 登记 `[[boot_args]]`：`name = "cpus"`, `kind = "debug-only"`, `default = "1"`, `owner = "core-kernel"`（或 `cpu`），并在 `source` 写明 XNU 原生来源 `osfmk/arm64/machine_routines.c:1125,1131,1177`（注意：`AGENTS.md` 规则 3 只禁“无参照的新开关”，`cpus` 是 XNU 原生参数，有明确参照；本卡不实际改 manifest）。
  2. 仅在 `boards/profiles/debug.toml` 的 `bootargs` 引用 `"cpus"`（保持 `daily.toml` 为空，不触碰 daily 默认路径），构建时走 `boot/darwin/config.py:272` 生成 token `cpus=1` → `boot/darwin/src/darwin_xnu.c:154` 写入 `CommandLine`。
  3. 用 `boot/integrate.py:3985` `--profile debug` 构建临时 RAM 镜像，单次 RAM boot。
  - 为什么这是 host 侧可静态保证正确的注入层：它走既有 `CommandLine` ABI 通道（`pe_bootargs.c:11`），在 `arm_init.c:449` `ml_parse_cpu_topology` **之前**已就位（`CommandLine` 在 XNU 入口前写好），不需要 loader 解析 Android boot 镜像 cmdline 或修改 ADT `state`。
- **验证假设**：若卡点来自 `topology_info.num_cpus` 相关循环（`ml_map_cpu_pio` 在 `machine_routines.c:1336` 的多 CPU MMIO 窗口映射）或后续拓扑遍历，`cpus=1` 后推进位置会发生可区分变化；若 L1 与 L2 停在完全相同的色带/阶段色，则说明卡点与 `num_cpus`（从核计数）无关，**排除从核拓扑变量**，转向 GIC/timer/`delay()`/MMIO 驱动因素。
- **预期判据与边界**：预期 `ml_map_cpu_pio` 映射次数减少（cpu0..5 变只 cpu0），并保证后续模型节点 `smp_secondary_start` 在 `cpus=1` 下不因缺 `FEATURE_SMP` 阻塞（对应模型测试 `test_mutant_1...`）。明确预期：**`cpus=1` 不会让 `fiq_context_init` 变安全，也不会让 SPMI/RPMh/`smc #0` 突然正常**——若 L2 反而更容易通过，只证明“多核窗口映射/拓扑计数”有贡献，仍需单独复核根因，不把 `cpus=1` 固化为长期隐藏 workaround。
- **风险**：低（XNU 原生参数，`cpu_config_correct` 保持 true，`machine_routines.c:1136` 不触发）；错误拼成 `cpumask` 或与其它参数混写会导致 `:639` panic（盲区内无文本，靠 L1/L2 对照色带识别，避免混写即可）。

### L3：单变量细分色带插桩（纯文本提案：只拆 `arm_init` 语句锚点，不改任何逻辑）

- **唯一变量**：在 `arm_init.c` 色带观测补丁中**只增加检查点写色带调用**（复用 `raphael_arm_init_bar_io` 高 VA 机制，不改执行顺序、不改硬件寄存器、不改超时/返回值），把 L1 定位出的盲区拆开。建议放置到**尚未使用的 band1 空闲槽位**（当前 band1 只用了 idx0/1，idx2..7 为空，见 §2.3 核对；或另开一条新 band 避免与历史定义混淆），保持 band0 idx0..7 原有位置与含义不变：
  - 若 L1 在盲区 A（`bar5`–`bar6`）失败：
    - 在 `arm_init.c:579` `serial_init()` 之后加槽 A2；
    - 在 `arm_init.c:580` `kernel_startup_initialize_upto(STARTUP_SUB_KPRINTF)` 之后加槽 A3；
    - 原 `bar6` 继续在 `kprintf`（`:581`）后 → 可直接区分卡在 `serial_init`（`/defaults` panic 类）、`kernel_startup_initialize_upto`（`PE_init_kprintf`/assert）还是 `kprintf`。
  - 若 L1 在盲区 B（`bar6`–`bar7`）失败，按命中区间优先级加：
    - `PE_create_console()`（`:621`）后；
    - `PE_init_platform(TRUE, &BootCpuData)`（`:634`）后；
    - `ml_map_cpu_pio()`（`:642`）后（`cpus=8` 基线下特别有用）；
    - `fiq_context_init(TRUE)`（`:658`）后；
    - 最终原 `bar7` 仍在 `raphael_kernel_bringup` 前。
  - 若 `bar7` 已亮、卡在 `raphael_kernel_bringup` 内：不动 XNU，改为观察已有的 5 级 splash 阶段色（`XNU_BOOT_ARGS`/`CLOCK_RPMH`/`PLATFORM`/`CPU`/`READY`）+ 失败红条（§3 已够区分 4 个大段，无需为 bringup 新造 boot-arg）；若需更细粒度，在一次性 RAM-only 诊断分支里把 `bringup_stage_show` 的调用拆到 `sm8150_spmi_arb_init` 前后（仅主机提案，实施卡另行审批，不加新 boot-arg 开关）。
- **验证假设与判据**：最后一个新增检查点色带与未点亮的下一个检查点之间就是唯一卡住/异常语句区间。所有新检查点都调用已验证的 `bar_io` 同函数，不引入新的映射路径。
- **风险**：极低（每条 `bar_io` 仅一次 `ml_io_map` + 有限条像素写，且 `ml_io_map` 早期路径已多次使用；唯一注意是每次映射消耗少量 `virtual_space_start`，故只加 3~5 个槽位、不全撒）。禁止同时调整任何子系统源码。

### L4：按定位结果进入对应**单一**硬件子系统前置闭合（每次只解锁一项能力，绝不多项打包）

前置：L1–L3 已把停点定位到唯一函数/模块步骤，且有了明确的源码级根因假设。

- **分支 L4-GIC/timer（若证据指向 vtimer/GIC 或定时器中断链）**：
  - 只做一个变量：按 `docs/gic-timer-route-analysis.md` 结论实施 **RAPHAEL 专用最小 GICv3 PPI 19 路由与时间基准适配**（否决只定义 `HAS_GIC_V3=1` 路径 a，原因见该报告 `:203-217` 与本报告 §2.2 `pe_init_fiq` 行），并配合 `T-M1-PRE-04` 的模型前提。保持 `cpus` 默认或显式 `cpus=1`（**二选一，选定后不再同时改 `cpus` 数值**——例如固定沿用 L2 已验证的 `cpus=1` 作为控制变量，新增的唯一变量是 GIC 路由适配补丁）。
  - 判据：越过 `early_boot_preempt`（`spllo`）后仍存活、有 timer tick 推进（`mach_absolute_time()` 前进）；未通过前绝不进入从核 `CPU_ON`。
- **分支 L4-bringup-delay/PMIC（若证据指向 `delay()`/`WFE` 或 SPMI/RPMh）**：
  - 只做一个变量：例如先单独验证 CNTVCT/event-stream 频率与唤醒匹配（依据实测 `CNTFRQ_EL0` 修正 `timebase-frequency` ADT/board 来源，若不符只改这一处），或只修 SPMI arbiter APID/version 适配；两者不得同批合入同一验证镜像。
  - 判据：`XNU_CLOCK_RPMH` 品红 → `XNU_PLATFORM` 橙 → `XNU_CPU` 紫 → `XNU_READY` 青逐级出现且无红条，再进入下一级单变量。
- **分支 L4-SMP（仅在 GIC/定时器/IPI 路由打通之后）**：
  - 固定其它参数，按 `cpus=2`（只 1 颗从核）→ `cpus=8` 逐级单变量验证（呼应 `docs/psci-smp-xnu-wiring-analysis.md:302-306` 的阶梯）；`cpus=2` 通过前不直接上 8 核；`processor_boot`/`PE_cpu_start_internal`/`ml_cpu_signal` 必须先完成 RAPHAEL 适配（不在未接线状态裸开多核），否则必撞 `IOCPU.cpp:101-107` 或 `ml_cpu_signal` panic。
- **UFS GDSC 与 root mount（最后独立单变量，不与 GIC/SMP 同轮）**：
  - 依据 T-M1-PRE-06 的 open-item，先以**只读 GDSC 状态读回或单独上电验证**确定 PHY GDSC（`0x77004` bit31）实际状态，再补最小 GDSC/regulator 前置；目标观测 `bsd_init` 中 `core/0004` USB/UDP 5140 sink 起来后 UFS root mount 的返回码日志，避开无文本 panic 盲区。

**阶梯核心一句话**：先用不改参数的 L1 看 `band0 idx5/6/7` 与 splash 阶段色把停点圈进唯一色带窗口，再单独加原生 `cpus=1`（只走 `debug` profile）剥离拓扑/从核计数变量，随后只加细分检查点色带精确定位单条语句，最后按根因每次只解锁 GIC/timer、SPMI/PMIC 或 SMP 中的一个子系统，绝不同时改多个子系统。

---

## 5. 双实现阶段依赖模型说明（与 `tests/test_post_arm_vm_startup_model.py` 对应）

- 模型覆盖 `arm_vm_init` 返回后 → `kernel_startup_initialize_upto(STARTUP_SUB_KPRINTF)` → `raphael_kernel_bringup`（`raphael_kernel_bringup` 调用点与内部）并延伸至 `machine_startup` 边界、SMP 从核启动策略、`spllo` preemption 门和 UFS 根挂载电源门。
- 节点 `StageSpec` 含 `requires`（前置阶段集合）、`needs_gic` / `needs_timer` / `needs_smp` / `needs_preempt` / `needs_ufs_power` 硬件/特性门与完成时点亮色带 `bar`，`cpus` 作为显式参数输入（有效域 `1..MAX_CPUS=8`，越界抛 `ValueError`——`cpus=0` 在真实源码中也会因无 boot CPU 触发 `machine_routines.c:1304` 断言）。
- **两套独立实现互验**：
  - `evaluate_closed`：不动点集合并求前置传递闭包，候选子序列按索引切片 `candidates[:i]` 直接推出完成集合，用闭式规则生成 `(missing_prereq, needs_gic, needs_timer, needs_smp, needs_preempt, needs_ufs_power)` 判定元组（其中 `needs_smp` 在 `cpus > 1` 且缺 `FEATURE_SMP` 时才失败），用闭式 reach 公式计算可达性与首个阻塞点；
  - `simulate_steps`：DFS 收集祖先集合后按给定 `order` 逐阶段执行，维护显式 `done` 集合，前置不满足或硬件门/从核策略不满足即记录停点并 `break`。
  - 测试在 **32 个特性子集 × `cpus ∈ {1,2,8}` × 全部 12 个目标阶段**全矩阵以及 **120 组固定种子乱序/缺失前置子序列**下断言两套输出 `ModelResult`（含 `can_reach`、`first_blocked`、`stop_reason`、`completed`、`lit_bars`）完全相等；同时验证了色带观察事实（例如 `timer_fiq_enable` 门阻塞时已点亮的是 `bar5` 和 `bar6`、缺 `bar7`，而 `kprintf_banner` 未完成前只有 `bar5`）。
- **源码顺序契约断言**：测试定位 `kernel/patches/xnu-11215.81.4/core/` 下同时含 `arm_vm_init(xmaxmem, args)` 和 `raphael_kernel_bringup(` 的唯一真实补丁（断言为 `0001`），对映射到模型阶段的 **4 个锚点**逐一做 `text.index(anchor_a) < text.index(anchor_b)` 严格顺序断言：
  1. `arm_vm_init_done` ↔ `"arm_vm_init(xmaxmem, args);"`
  2. `stack_guard_and_bar7` ↔ `"__stack_chk_guard &= ~(0xFFULL << 8);"`
  3. `raphael_kernel_bringup` ↔ `"int bringup_status = raphael_kernel_bringup(args);"`
  4. `machine_startup_boundary` ↔ `"machine_startup(args);"`
  并验证模型 `STAGE_NAMES` 顺序与锚点顺序一致、`core/0001` 中 `raphael_kernel_bringup` → `panic` → `machine_startup` 顺序、以及 `core/0003`/`core/0004` 中 USB 先于 `inittodr`、根挂载在 `inittodr` 之后的文本顺序，附反向锚点必失败的非永真自检。
- **5 个固定输入变异负例**（≥3 要求）：
  1. 去掉 `cpus=1` 在 `needs_smp` 门中的豁免 → `cpus=1` 无 SMP 特性时被误判阻塞在 `smp_secondary_start`（与基线 `can_reach`/`first_blocked` `assertNotEqual`）；
  2. 用 `replace` 移除 `timer_fiq_enable` 的 `needs_gic` → 无 GIC 特性时错误通过并点亮 `bar7`（`can_reach`/`lit_bars` 与基线 `assertNotEqual`）；
  3. 交换 `kprintf_banner` 与 `serial_and_kprintf_upto` 顺序 + 变异出“忽略 `requires` 的闭式模型” → 闭式变异误报通过而参考模拟器报 `missing_prereq`（`assertNotEqual` 抓出双实现分歧）；
  4. 移除 `early_boot_preempt` 的 `needs_preempt` → 缺 preempt 特性时错误直达 `ufs_root_mount`（`first_blocked` 与结果 `assertNotEqual`）；
  5. 向特性集硬塞 `FEATURE_SMP` → `cpus=8` 无真实 SMP 接线时被误判通过 `smp_secondary_start`（与正常输入模拟器 `assertNotEqual`）。
  所有非法输入（`cpus=0/-1/9/True`、未知阶段、重复阶段）均用 `assertRaises(ValueError)` 验证两套实现一致拒绝。

---

## 6. Open-item 与未验证清单（无证据处明确不臆造）

1. **插桩色带的真机覆盖状态**：overnight `0007` 检查点补丁不在本分支基线内（本仓 `core/` 只有 `0001..0007` 正式补丁，其中 `core/0007` 是 physmap 对齐），`core-kernel` `manifest.toml:28` `next_action` 显示 `T-M1-16` retry-10 镜像仍待手机从 rose halt 恢复到 fastboot 后执行。因此 `band0 idx5/6/7` 在真机上实际点亮到哪一格目前**无本轮真机证据**。
2. **SM8150 `CNTVCT_EL0` 与 CNTKCTL event stream 在 `arm_init` 阶段的实际频率与 `WFE` 唤醒行为**：源码核对确认 `delay()` 会走 `rtclock.c:525-528` 的 `WFE` + `mach_absolute_time()` 循环，但 `CNTFRQ_EL0` 实际值、`CNTVCT` 是否被 ABL 正确初始化走表、19.2 MHz 换算是否与实际计数率一致，仍需真机读回/节拍测量确认；这直接决定 SPMI/RPMh 内部轮询是正常超时返回还是长期卡住。
3. **RPMh RSC 版本/TCS 完成、SPMI arbiter 版本与 APID 映射、`smc #0` ATF PSCI VERSION 返回、PMIC PON `REV2`/RTC 寄存器与 WDT `WDT_EN` 硬件读回**：各 manifest 均标 `porting` 与“未真机验证”（`core-kernel`/`platform`/`cpu` `manifest.toml:3,19,27`），本报告只能给出成功路径与确定返回码，不能预言哪一步一定成功或失败。
4. **`ml_map_cpu_pio` 映射窗口的 `virtual_space_start` 剩余预算**：D22AP `cpu0..5` 的 `cpu-impl-reg`/`coresight-reg` 原始 `prop[0]`/`prop[1]` PA 与长度未逐条打印核对（本报告只核对了属性名存在性与 XNU 的 16 字节解析规则），若某 `prop[1]` 长度异常大会额外消耗早期 VM 映射窗口；具体数值与地址映射是否触发下游解引用留作真机/进一步只读取证 open-item。
5. **`core/0003` 根挂载在 GDSC 未上电时的具体 UFS 返回码**：源码确认非零会触发 `core/0003` panic（`:310-312`），但 GDSC 关闭时具体表现为控制器 DORMANT 状态轮询超时、PHY link 失败还是 DMA 错误（对应 `docs/ufs-init-sequence-analysis.md` 中 `root_mount_internal` 返回码 2/3 还是更后阶段）取决于真机寄存器读回，主机侧不能预先锁定唯一返回码。
6. **后续 `kernel_bootstrap` / `PE_init_iokit` / IOKit 平台匹配在 D22AP ADT 上的行为**：`IOKit` 匹配 Apple `/arm-io/pmgr`/`aic`/CPU 节点时是否会因 PMGR MMIO、缺失 IOKit 平台实现或 `IOCPU` 状态机而卡死/panic，超出纯静态顺序分析可完全证明的范围（尤其 `PE_init_iokit` 前无 USB/UDP 日志通道，`core-kernel` limits 已指出此观测盲区）。需要在 L1–L3 色带跨过 `raphael_kernel_bringup` 后另行取证。
7. **UFS PHY GDSC 上电前真机状态**：沿用 T-M1-PRE-06 `docs/ufs-init-sequence-analysis.md:249` 结论为 open-item（无 GDSC 开启/读回逻辑，不能假设 ABL 遗留 ON 一定成立或一定 OFF）。
8. **本卡未落任何代码与配置改动**：上述 `cpus=1` 的 manifest 注册 + `debug.toml` 引用 + `--profile debug` 构建、`L3` 细分色带、GIC/timer/SMP/UFS 前置适配全部仅为文本提案；模型中的 `needs_gic`/`needs_timer`/`needs_preempt`/`needs_ufs_power` 是**推进安全门控**抽象，不等同于声称对应 C 语句在缺少该特性时立刻在同一行卡死（例如 `fiq_context_init` 本身会返回，危害在后续开中断后兑现，已在 §2.2 明确区分）。
