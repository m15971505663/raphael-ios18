# T-M1-PRE-05 — PSCI 8 核启动与 XNU SMP 入口衔接主机取证及方案

- **状态**：done
- **依赖**：无（纯主机只读源码取证 + PSCI 参数/拓扑模型；服务 `T-M1-16` M1 Gate 8 核 online 指标与 `cpu` 子系统）
- **证据**：实现提交 `ecb53fa479a2b8eb61c6634847bf2fc6a6d32448`（分支 `feat/T-M1-PRE-05`，kimi-k3.2-flash 子 Agent 本地提交未 push），经主控 `--no-ff` 合并入本地 `main`（merge commit `3accbcc753ecf113ec6b508dfb8aa5d6590e76ed`）。严格 2 个新增文件（`docs/psci-smp-xnu-wiring-analysis.md`、`tests/test_psci_smp_wiring_model.py`），既有文件 0 改动。主控独立复核抽查 pinned `start.s`（`start_cpu` 要求 `x20=boot_args PA`/`x21=cpu_data PA`、无 `HAS_CLUSTER` 时 `reset_vector` 用 `MPIDR & 0xFF` 匹配 `CPU_PHYS_ID`）与 `IOCPU.cpp` `USE_APPLEARMSMP` 分支属实；独立重跑 `./tools/check`（分支 1008 tests / 79 modules 全绿）与模型测试 20 tests（含 ≥5 个变异负例）OK，合并后 `main` `./tools/check` 全绿，`evidence --check` 基线 2 条历史 warning 无新增。证据目录 `调试记录/2027-01-01-psci-smp-wiring-analysis/`。
- **未测/遗留**：纯主机预研卡，未改任何驱动源码或 XNU 补丁、未做真机 PSCI `CPU_ON` 验证；实施卡需覆盖报告指出的入口跳板（PA 入口 `x21`/`x20` 设置后跳 `_start_cpu`）、`IOCPU.cpp` 非 AppleARMSMP 指针误用（`PE_cpu_machine_init`/`PE_cpu_signal*` 亦需一并处理）、`reset_vector` 匹配陷阱，以及 M1 稳定 SMP 依赖 B5 GICv3 SGI/IPI 路由（可先用 `cpus=1/2/8` boot-arg 阶梯做后续单变量验证）；未 push `main`。
- **目标**：针对 `cpu` manifest 明确记录的缺口（`secondary entry point/context are still caller-supplied`、bringup 未调用 `sm8150_cpu_start_secondaries`）与 `PRE-MORTEM.md` B6（XNU `PE_cpu_start_internal` 依赖 Apple `gPMGR->enableCPUCore`，而本仓 PSCI 驱动未接入 XNU SMP 启动链），做严格主机只读取证：理清 XNU arm64 从核启动所需的入口 ABI、per-CPU 数据/栈初始化、MPIDR 匹配与 IPI 要求，对照本仓 PSCI `smc #0` 实现给出最小接线方案提案文本与双实现模型测试。**本卡不改任何现有代码/补丁/配置。**

## 一句话边界（硬约束）
只允许**新建** 2 个文件（`A` 状态）：`docs/psci-smp-xnu-wiring-analysis.md` 与 `tests/test_psci_smp_wiring_model.py`；**既有文件零修改、零删除**。不运行 `tools/xnu-tree sync/export/verify`，不写主仓 `research/` bare 缓存，不碰手机/队列，不 push（仅本地 commit 到 `feat/T-M1-PRE-05`），不合并 `main`。

## 已核实的取证入口与文本红线
- pinned XNU commit 见 `pins/xnu.toml [xnu]`（当前 `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`）。bare 仓只读绝对路径：`/home/zengfan/文档/默认项目/k20pro/raphael-ios18/research/xnu/xnu.git`（只用 `git --git-dir=<路径> show/grep` 只读读对象，不写不 fetch 不 gc）。本仓补丁对 `start.s`/`arm_init.c`/`cpu.c`/`processor.c`/`MakeInc.def`/`RAPHAEL.h`/`files.arm64` 的影响必须 grep `kernel/patches/xnu-11215.81.4/` 确认（区分上游行号与本仓有效代码）。
- **文本格式红线**：git 跟踪文本不含 `/home/`、`/Users/`（报告命令示例用 `<xnu-cache>` 占位）、废弃旧仓全名（`UniXNU-raphael-iOS18-K20Pro`、`UniXNU-raphael-next`）、私钥/序列号/MAC；引用 Linux DTS 写纯文本 `path:line`，不写 `linux:mainline:` 前缀；Python 首行带 docstring 或 SPDX。

## 必须回答的取证问题（精确到文件+行号与真实符号名，禁止凭经验编造函数名）
1. **XNU arm64 secondary CPU 入口契约（`osfmk/arm64/start.s`）**：
   - 读 pinned `start.s`（以及本仓补丁是否修改过它）冷启动 `start_first_cpu` 与 **warm-reset/secondary 分支**（`x21` 非 0 路径、标签名如 `start_cpu`/`Lsecondary` 等，先读代码确认真实标签/导出符号）：入口寄存器约定（哪个寄存器传物理 `boot_args`/`cpu_data` 地址或 per-cpu 数据，`x21`/`x20`/`x0` 各自含义）、入口地址是物理地址还是 KVA（MMU 开启前还是后跳转）、`start_cpu` 对 TTBR1/`cpu_ttep`/`SP_EL1`/栈/`ml_parse_cpu_topology` 与 `TPIDR_EL1` 的设置流程（逐条列汇编行号）；
   - `start_cpu` 如何获取 per-cpu 数据（`CpuDataEntries[cpu_number]` 还是 `cpu_data_ptr` 参数？读源码确认 `x21` 装载逻辑，对照 `arm_init.c` 中 `BootCpuData`/`CpuDataEntries`/`master_cpu` 初值设置行）；
   - 从核启动后在哪里自旋等待（哪个全局变量，如 `cpus_started`/`cpu_lrank`/启动屏障/条件变量，给出真实变量名与源码行）以及何时触发 IPI。
2. **XNU 上层 CPU 启动调用链**：
   - grep `PE_cpu_start`、`ml_cpu_start`、`cpu_machine_start`、`start_cpu` 在 `osfmk/arm64/cpu.c`、`osfmk/arm/cpu.c`、`iokit/Kernel/arm/AppleARMSMP.cpp`、`iokit/Kernel/IOCPU.cpp`（按本仓实际编译包含的文件确认哪个编译进 RAPHAEL `MASTER`：`USE_APPLEARMSMP` 宏在 RAPHAEL 下是否定义）；
   - 找出 XNU 在非 Apple 构建下启动从核最终调用的平台函数指针/导出符号（例如 `ml_cpu_start` 或 `machine_start_cpu` 或 `PE_cpu_start` 函数指针表），列出它要求的参数（CPU id / phys_id、上下文指针等）、返回语义与链接状态（当前 RAPHAEL 内核 `kernel.macho` 或 `config/RAPHAEL.unavailable.exports` 是否已提供/缺失）；
   - 8 核 MPIDR/`reg` 拓扑匹配：`ml_parse_cpu_topology` 解析出的 `topology_info.cpus[i].phys_id` 与本仓 `board.toml`/`boot/adt` 注入的 `reg` 值关系（注意主控已知当前 `kernel.adt` 里 `cpu1` 的 `reg` 文件字节为 `00 01 00 00`，小端 uint32 读为 `0x100`——核实 `ml_is_boot_cpu`/`ml_get_cpu_number(phys_id)` 与 PSCI `MPIDR` 硬件读取值之间是否需要做字节序/字段映射！这一点非常重要，用源码与 ADT 字节实证分析）。
3. **本仓 PSCI 与 bringup 现状**：
   - 读 `drivers/soc/sm8150/cpu/src/sm8150_cpu.c`（约 `:313` `sm8150_cpu_start_secondaries` 及 PSCI `CPU_ON`/`SMC` conduit）与对应头文件/`module.json`：PSCI function ID 数值与来源、调用参数 `(x0=function_id, x1=target_cpu, x2=entry_point, x3=context_id)` 打包逻辑、`target_cpu` 用的是 CPU 索引还是 `MPIDR`、返回码定义、`smc #0` glue 位置；
   - 读 `drivers/board/raphael/bringup/src/raphael_bringup.c`（约 `:190-340`）当前 CPU/时钟初始化流程（`sm8150_cpu_init`/`sm8150_cpu_prepare_clocks` 顺序、是否有 `XNU_CPU` 撤防看门狗标记）以及它导出给 XNU 的 hook 函数签名（对照 `core/0001` 在 `arm_init` 中调用 `raphael_kernel_bringup` 的位置：该调用在 `processor_bootstrap` 之后还是 `arm_vm_init` 之后——确认 bringup hook 被调用时 MMU/页表/锁的状态，判断从核启动应该放在 bringup 内还是 XNU `processor_bootstrap` 的 `PE_cpu_start` 回调中）。
4. **最小接线方案提案（仅文本，不落盘代码）**：
   - 给出推荐单一最小机制：入口函数（用 XNU `start_cpu` 还是受控二级跳板设置栈/参数后跳 `start_cpu`——比较两者对 `x21`/`x20`/`BootCpuData` 的要求后选定，不拍脑袋）、`entry_point` 物理地址怎么从当前运行映射求出（`kvtophys`/链接地址转换，在 bringup 阶段 TTBR0/TTBR1 状态下的正确换算 API，附源码行号）、`context_id` 传什么（CPU index 或 `cpu_data` 物理地址，必须与入口读取约定严格自洽）、`cpus`/`cpumask` boot-arg 与 `state`（当前 ADT `cpu1..7` 是 `"waiting"`）对 SMP 的影响（XNU 是否只在 `cpus` 数量内启动，`topology_info.num_cpus` 包含 `"waiting"` 节点吗——用 `ml_parse_cpu_topology` 代码证明：该函数并不跳过 `"waiting"`，只有 `ml_is_boot_cpu` 记录 `boot_cpu`，所以 `num_cpus` 仍会计入 8 颗，确认这点并写明！）；
   - 启动超时与失败判据（禁止无依据 sleep/重试；用 pinned/ARM PSCI 规范的 AFFINITY_INFO 或计数器等待机制给出来源化提案）、GIC SGI IPI 的最小依赖（若 PSCI 启动后从核在 XNU 自旋屏障等待 IPI，明确指出需要 B5 GIC SGI 路径，或在方案里说明从核启动时的唤醒机制依赖）；
   - 实施时的文件归属与验证分层（哪些放 portable 可 host test、哪些属 XNU 胶水/bringup、如何不改 `daily` 默认路径直到单变量验证通过——给出建议，由主控后续立实施卡裁决）。

## 模型测试 `tests/test_psci_smp_wiring_model.py`（纯标准库 unittest，<5 秒，离线离线）
- 顶部常量逐个注释 pinned 文件+行号或本仓源码文件+行号出处（PSCI function ID、`x1..x3` 参数语义、入口步长/对齐约束、`ml_topology_cpu_t` 与 ADT `reg` 字节布局常量等）。
- **双实现互验**：
  - PSCI `CPU_ON` 参数封包（`(func_id, target_cpu, entry_pa, context_id)` 到 SMC 参数结构/32 位 vs 64 位函数号编码）用**闭式编码函数**与**逐字段寄存器字典/列表参考模型**互验；
  - `reg` ADT 字节到 `phys_id`、再到 `target_cpu`（MPIDR 编码）的映射：建一个显式模拟小端字节读/字段提取的参考实现与闭式公式互验，并在 `cpu0..7` 当前 ADT `reg` 值（从 `boot/adt` 或报告给定的已核实字节模式参数化，测试不读私有 ADT 文件）+ 异常/超范围 MPIDR 边界上断言映射行为与报告结论一致；
  - 从核入口上下文布局偏移（参数偏移、栈对齐 16 字节要求等）双模型互验，覆盖边界（MPIDR AFF1/AFF0 边界、超 8 核 id、非对齐入口物理地址拒绝等）。
- **≥3 个模型变异负例**：固定保证受影响的测试输入点断言差异/异常（例如 (a) 漏做 ADT `reg` 字节序/偏移换算把 `0x100` 直接当 AFF0 传给 PSCI target、(b) `entry_pa` 用 KVA 而非 PA 未转换、(c) `next`/context 参数槽位错位把 `context_id` 塞进 `entry_pa` 槽或栈未 16 字节对齐判合法），用 `assertNotEqual`/`assertRaises` 验证被抓住。

## 验证、证据与交付
- 新文件先 `git add` 再跑干净系统环境全量门禁：`env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/home/zengfan TMPDIR=/tmp LANG=C.UTF-8 LC_ALL=C.UTF-8 ./tools/check` 全绿；同环境跑 `python3 -m unittest -v tests.test_psci_smp_wiring_model`、`python3 tools/tasks validate --check-board`、`python3 tools/evidence --check`。
- 证据归档 `/home/zengfan/文档/默认项目/k20pro/调试记录/2027-01-01-psci-smp-wiring-analysis/`（`README.md`、`结论.md`、脱敏 `commands.txt`（用 `<repo>`/`<wt>` 占位）、`logs/` 测试输出与源码关键行号摘录）；若写 `evidence.json`：`date="2027-01-01"`、`topic="psci-smp-wiring-analysis"`、无 `/home/`，用主仓 `tools/evidence`（先 `--help`）验证无新增 warning（基线 2 条）。
- 本地 commit（message `docs: analyze PSCI 8-core and XNU SMP entry wiring` ≤80 字符），**不 push、不合并 main**。不碰手机/队列/任务卡状态/`TASKS.md`/`STATUS.md`/`tests/test_tasks_board.py`。只在指定 worktree（见主控 prompt）工作，每次 Bash 先 `cd <worktree>`。

## 最终返回报告格式
```text
任务：T-M1-PRE-05
结果：完成 / 阻塞 / 失败
提交：<commit sha 与分支 feat/T-M1-PRE-05>
验证：<模型测试数与变异负例、./tools/check 测试数、validate/evidence 结果>
证据/产物：<2 个新建文件路径、证据目录路径、secondary 入口 ABI 要点、ADT reg 字节序/MPIDR 核对结论、最小接线核心结论一句话>
未测/遗留：<未落代码/未真机验证、对 GIC IPI 的依赖项>
```
