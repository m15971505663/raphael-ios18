# T-M1-PRE-09 — `arm_vm_init` 返回后至 `raphael_kernel_bringup` 启动序列与卡点预研

- **状态**：done
- **依赖**：无（纯主机只读源码取证与启动阶段依赖模型，为 M1 主线跨过 `arm_vm_init` 后的下一段推进提前排雷）
- **证据**：实现提交 `1c3daa6`（分支 `feat/T-M1-PRE-09`，kimi-k3.2-flash 子 Agent 本地提交未 push），经主控 `--no-ff` 合并入本地 `main`（merge commit `0f6ef47`）。严格 2 个新增文件（`docs/post-arm-vm-init-startup-analysis.md`、`tests/test_post_arm_vm_startup_model.py`），既有文件零改动。主控独立复核：分支 worktree `./tools/check` 全绿（1047 tests / 82 modules）；合并到 `main` 后的 `test_tasks_board` 报错仅因主控并行在 `docs/tasks/` 预写下一波 `T-M1-44.md` 尚未 `tasks generate` 导致看板文件不同步（非 PRE-09 模型或源码问题），随本次 `tools/tasks generate` 一并修复并全量验证。报告精确核实 `arm_init` 时间线（`machine_set_current_thread`/`cpu_bootstrap`/`rtclock_early_init`/`timer_call_init`/`cpu_init`/`processor_bootstrap` 均在 `arm_vm_init` 前，`raphael_kernel_bringup` 在 `arm_init` 内 `machine_startup` 前），并给出 `fiq_context_init`/`PE_init_platform(TRUE)`/`raphael_kernel_bringup` 风险与 `cpus` boot-arg 传递通道（`boards/profiles` → `ci_startup_bootargs`）单变量阶梯。证据 `调试记录/2027-01-01-post-arm-vm-startup-analysis/`。
- **未测/遗留**：纯主机预研卡，提案文本未落代码/补丁/profile 配置、未做真机 `cpus=1` 验证；`core/0001` 在 bringup 非零返回时 panic，SMP `IOCPU.cpp` 非 AppleARMSMP 分支与 GIC timer FIQ 开放风险留后续主线窗口验证；未 push `main`。
- **目标**：梳理 XNU `arm_init()` 从 `arm_vm_init` 返回后到调用本仓 `raphael_kernel_bringup(args)`（含其内部）的精确函数调用序列、各阶段对 GIC/定时器、PMGR/电源、IOKit/SPTM/PPL、CPU 拓扑与 `gPicBase` 的依赖，找出在 RAPHAEL（无 GICv3 宏、`pe_init_fiq` 现状、Apple timer 寄存器配置现状）最可能卡死或 panic 的启动阶段，给出配合 `cpus=1/2/8` 等原生 boot-arg 的单变量推进阶梯提案文本与双实现阶段依赖模型。**本卡不改任何代码/补丁/配置。**

## 一句话边界（硬约束）
只允许**新建** 2 个文件（`A` 状态）：`docs/post-arm-vm-init-startup-analysis.md` 与 `tests/test_post_arm_vm_startup_model.py`；**既有文件零修改、零删除**。不运行 `tools/xnu-tree`，对主仓 `research/xnu/xnu.git` bare 仓只做 `git --git-dir=... show/grep` 只读，不触碰手机/`tools/device`/`fastboot`/`adb` 或队列，不合并 `main`、**不 push**（仅本地 commit 到 `feat/T-M1-PRE-09`）。

## 已核实的上下文与取证入口（主控已确认部分事实，直接据此深入）
- pinned XNU commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`；本仓补丁在 `/home/zengfan/文档/默认项目/k20pro/raphael-ios18/kernel/patches/xnu-11215.81.4/`（重点读 `core/0001`、`core/0002`..`core/0006` 的 subject 与 diff——先核对哪个补丁把 `raphael_kernel_bringup` 插进了 `arm_init`，不要凭印象猜编号）。
- `arm_init.c` 有效代码（pin + `core/0001`）：`PE_init_platform(FALSE, args)` 后已有 `configure_timer_apple_regs()`、`wfe_timeout_configure()`、`wfe_timeout_init()` 并在真机跑过（`phase_bar(0)` 在其后 `configure_misc_apple_regs(true)` 后点亮）；`ml_parse_cpu_topology()` 后至 `arm_vm_init` 之间还有 `machine_set_current_thread`/`cpu_bootstrap`/`rtclock_early_init`/`timer_call_init`/`cpu_init`/`processor_bootstrap` 等调用（以 pin 源码真实行号与顺序为准！`core/0007` 早期注释里的 phase_bar 映射可参考但要以 pinned `osfmk/arm/arm_init.c` 源码为准逐一核对——特别注意这些函数里有些在 `arm_vm_init` **之前**已经跑过了，有些在 `arm_vm_init` **之后**才跑，必须区分清楚真实顺序，不能照搬注释分组）。
- 观测 worktree（只读参考，严禁修改）：`/home/zengfan/文档/默认项目/k20pro/worktrees/overnight-m1-guard/kernel/patches/xnu-11215.81.4/core/0007-add-overnight-arm-init-checkpoint-bars-for-m1-window.patch`（含 band0 idx5/6/7 现有锚点：`arm_vm_init` 后 `bar_io(5)`、`kernel_startup_initialize_upto(STARTUP_SUB_KPRINTF)` 后 `bar_io(6)`、`raphael_kernel_bringup` 前 `bar_io(7)`）。
- 本仓 `raphael_kernel_bringup` 实现源码（在 `drivers/` 下 grep `raphael_kernel_bringup` 定位真实文件与行号，以及它调用的 `core-kernel`/`platform`/`storage`/`usb` bringup 步骤）、`drivers/board/raphael/bringup/`、`kernel/subsystems/*/manifest.toml`（只读 `status`/`limits`/`next_action`）。
- `docs/gic-timer-route-analysis.md`（`T-M1-PRE-04` 已合入 `main` 的报告，含 `RAPHAEL.h` 未定义 `HAS_GIC_V3`、`pe_init_fiq` 为空、Apple PPI 27 vs 高通 PPI 基数 16 结论）与 `docs/psci-smp-xnu-wiring-analysis.md`（`T-M1-PRE-05` 报告，`cpus` boot-arg 对 `ml_parse_cpu_topology`/`num_cpus` 的作用及 `IOCPU.cpp` 非 AppleARMSMP 分支问题）均可只读引用。
- **文本格式红线**：git 跟踪文本不含 `/home/`、`/Users/`（命令示例用 `<repo>`/`<xnu-bare>` 占位）、废弃旧仓全名（`UniXNU-raphael-iOS18-K20Pro`、`UniXNU-raphael-next`）；路径写纯文本相对路径 `<path>:<行号>`。Python 首行 SPDX/docstring。新文件先 `git add` 再跑 `./tools/check`。

## 必须回答的取证问题（逐条给文件+行号，无证据标 open-item）
1. **精确调用时间线（区分 `arm_vm_init` 前与后）**：
   - 从 pinned `osfmk/arm/arm_init.c`（并结合 `core/0001` 补丁改动）列出从 `configure_timer_apple_regs()` 到 `arm_vm_init` 的完整真实语句序列，以及 **`arm_vm_init` 返回后一直到 `raphael_kernel_bringup(args)` 调用点的完整语句序列**（含 `#if` 条件编译宏在 RAPHAEL 配置下是否成立及判断依据）；明确标注哪些检查点已被现有色带覆盖（band0 idx5/6/7、band1 idx0/1）。
   - 若 pin 中 `arm_init` 后段调用受 `arm_init` 参数或 `PE_init_platform` 返回值影响，逐一写出真实条件表达式。
2. **每个后段函数的不可返回/早卡风险分级**：
   - 对 `arm_vm_init` 后的每个关键函数（如 `kernel_startup_initialize_upto` 各 `STARTUP_SUB_*` 阶段、`machine_set_current_thread`/`cpu_bootstrap`/`rtclock_early_init`/`timer_call_init`/`cpu_init`/`processor_bootstrap`/`ml_processor_register`/`PE_init_platform(TRUE, ...)`/`pe_init_fiq`/`IOKit`/`bsd_init` 等，按源码真实顺序与所在位置归类）：读 pinned 函数体或关键子调用，指出它在 RAPHAEL 下会访问什么硬件/全局表（Apple PMGR 地址、`gPicBase`/`gTimerBase`、`ml_cpu_signal` 的 `HAS_IPI` panic、`rtclock` 对 `gTimerBase`/`gPEClockFrequencyInfo` 的依赖、timer interrupt PPI 路由、preemption 开启后中断/抢占、SMP 从核 `cpus` 默认数量导致 `processor_bootstrap`/`processor_start` 拉起从核时的行为），给出**高/中/低风险**及具体源码行号理由。
   - 特别关注 `num_cpus` 默认是 8（来自 `/cpus` 迭代计数）时，XNU SMP 启动路径在非 AppleARMSMP/`PE_cpu_start` 现状下会走到哪里（与 `T-M1-PRE-05` 结论交叉核对：`IOCPU.cpp` 指针误用或 `ml_cpu_start` 空实现等），论证为什么 `cpus=1` boot-arg 是降低 `arm_init` 后段变量的有效手段、以及它如何与 loader/FDT/bootargs 传递配合（只读核对 `boot/` 或 profile 里 boot-args 的注入方式并给路径行号，不改它们）。
3. **`raphael_kernel_bringup` 内部顺序与外部依赖**：
   - 读本仓 `raphael_kernel_bringup` 真实实现，列出它按顺序调用的每个模块 bringup 步骤、各步骤返回码/失败处理（是否 panic/hang/继续）及对应阶段本仓 `manifest.toml` 的成熟度；指出哪些步骤在 GIC 未就绪/UFS GDSC 未上电（引用 `T-M1-PRE-06` 结论）时会卡住或返回非零导致 `arm_init` 失败路径。
4. **最小单变量推进阶梯提案（仅文本）**：
   - 设计 3~5 级单变量验证阶梯（例如：L1 保持当前 8 核默认参数先看 `arm_vm_init` 后第一锚点 `band0 idx5/6/7`；L2 若卡在 SMP/timer 段用 `cpus=1` boot-arg 单变量隔离从核变量——说明 boot-args 从哪一层传入最安全；L3 再进入 `kernel_startup_initialize_upto`/`rapael_kernel_bringup` 内部分段色带等），给出每级验证假设、预期色带/外部观测判据与风险，禁止一次性同时改多个子系统。

## 模型测试 `tests/test_post_arm_vm_startup_model.py`（纯标准库 unittest，离线 <5 秒）
- 顶部命名常量注明来源（`STARTUP_SUB_*` 阶段枚举值、boot-arg 字符串、关键函数名/源码相对路径与行号）。
- **双实现互验**：建立 `arm_vm_init` 后 → `kernel_startup_initialize_upto(STARTUP_SUB_KPRINTF)` → `raphael_kernel_bringup` 的阶段依赖/配置模型（节点含前置阶段集合、所需硬件/特性门如 `needs_gic`、`needs_smp`、`needs_preempt`、`needs_ufs_power` 与 boot-arg 参数 `cpus`）：一套用**依赖与门控闭式判定器**（输入目标阶段、`cpus` 值、GIC/timer/外设就绪特性集，计算能否执行到该阶段及首个阻塞阶段），另一套用**逐阶段执行模拟器**（按拓扑顺序模拟执行各阶段，遇到未满足硬件门或从核启动策略触发阻塞/失败则记录停点）在多组配置与乱序/缺失前置输入下断言输出完全一致。
- **源码契约静态核对**：测试用 `Path(__file__).resolve().parents[1]` 读取仓库内真实补丁文本（定位含 `arm_vm_init(xmaxmem, args)` 或 `raphael_kernel_bringup(` 的真实补丁文件），断言模型引用的 ≥4 个关键调用锚点在补丁文本里按模型声明的先后顺序出现（用 `text.index(anchor_a) < text.index(anchor_b)` 验证顺序，不写永真断言）。
- **≥3 个模型变异负例**：固定保证受影响的输入点用 `assertNotEqual`/`assertRaises` 抓差异（例如：① 忽略 `cpus=1` 对从核启动门的约束使 SMP 阻塞模型误判通过；② 把 `needs_gic` 门从 FIQ/timer 阶段移除后阻塞判定消失；③ 交换 `kprintf` 初始化与依赖它的日志步骤顺序后闭式模型与参考模型某方未检出而测试抓出差异）。运行 <5 秒，不读网络、`/tmp` 或仓库外私有文件。

## 验证、证据与交付
- 新文件先 `git add` 再跑干净系统环境（不传 `dangerouslyDisableSandbox=true`）：
  `env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/home/zengfan TMPDIR=/tmp LANG=C.UTF-8 LC_ALL=C.UTF-8 ./tools/check` 全绿（基线 1034 tests / 81 modules 之上加本卡新模块与测试数）；同环境跑 `python3 -m unittest -v tests.test_post_arm_vm_startup_model`、`python3 tools/tasks validate --check-board` 与主仓 `python3 tools/evidence --check`（先 `--help` 确认 `--evidence-dir` 语义后校验本卡目录无新增 warning，基线 2 条）。
- 证据归档 `/home/zengfan/文档/默认项目/k20pro/调试记录/2027-01-01-post-arm-vm-startup-analysis/`（`README.md`、`结论.md`、脱敏 `commands.txt`、`logs/` 测试输出与关键源码/补丁顺序摘录；若写 `evidence.json`：`date="2027-01-01"`、`topic="post-arm-vm-startup-analysis"`、无 `/home/`）。提交前 `git status --porcelain` 干净。
- 本地 commit（message `docs: analyze post arm_vm_init startup sequence gates` ≤80 字符），**不 push、不合并 main**。绝不改任务卡状态行、`TASKS.md`、`STATUS.md`、`tests/test_tasks_board.py`。只在指定 worktree（`/home/zengfan/文档/默认项目/k20pro/worktrees/T-M1-PRE-09`，分支 `feat/T-M1-PRE-09`）工作，每次 Bash 先 `cd` 自检，Read/Write 用绝对路径。

## 最终返回报告格式
```text
任务：T-M1-PRE-09
结果：完成 / 阻塞 / 失败
提交：<commit sha 与分支 feat/T-M1-PRE-09>
验证：<模型测试数与变异负例、./tools/check 测试数与模块数、validate/evidence 结果>
证据/产物：<2 个新建文件路径、证据目录路径、arm_vm_init 后关键高风险函数 Top3 及行号理由、raphael_kernel_bringup 所在补丁/文件位置、单变量阶梯提案核心一句话>
未测/遗留：<未落代码/未真机验证、open-item 清单>
```
