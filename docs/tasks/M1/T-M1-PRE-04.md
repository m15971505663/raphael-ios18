# T-M1-PRE-04 — GICv3 与 ARM 架构定时器路由主机取证及最小接线方案

- **状态**：done
- **依赖**：无（纯主机只读源码取证 + 数学/地址模型；服务 `T-M1-16` 跨过 `ml_parse_cpu_topology` 进入 `arm_vm_init`/定时器阶段的后续接线准备）
- **证据**：实现提交 `d2b88a2ebe6660138ff2903b637ea498fe0c8e7f`（分支 `feat/T-M1-PRE-04`，kimi-k3.2-flash 子 Agent 本地提交未 push），经主控 `--no-ff` 合并入本地 `main`（merge commit `35cdc85da0d5379c3e71878b6dd1888effc6d41a`）。严格 2 个新增文件（`docs/gic-timer-route-analysis.md`、`tests/test_gic_timer_route_model.py`），既有文件零改动。主控独立复核：白名单精确、在 worktree 独立重跑 `./tools/check` 全绿、模型测试 17 个全过（含双实现互验与 4 个变异负例），合并后干净 `main` 上 `./tools/check` 全绿。证据归档 `调试记录/2027-01-01-gic-timer-route-analysis/`（`evidence` 基线 2 条历史 warning 无新增）。关键结论：SM8150 GICD `0x17a00000`、GICR `0x17a60000`（8 个红分发器，步长 `0x20000`）；高通定时器 `GIC_PPI` 基数为 16（virtual timer INTID 19），非 Apple 基数 32/PPI 27；D22AP ADT 缺 GIC 节点会致 `gPicBase` 误映射；提出平台层自足 GICv3 Group0 PPI 驱动加 `pe_init_fiq`/`sleh_fiq` 胶水文本方案。
- **未测/遗留**：纯主机预研卡，提案文本未落驱动代码/补丁/`board.toml`/manifest，未做真机 EL/FIQ 投递与 `SCR_EL3.FIQ` 验证；后续实施卡需在 M1 主线窗口允许时接入（B5 同时是从核 IPI/SGI 前提）；未 push `main`。
- **目标**：针对 `PRE-MORTEM.md` B5 高优先风险（`RAPHAEL.h` 未定义 `HAS_GIC_V3` 使 `pe_init_fiq()` 为空、`pe_identify_machine` 的 `gPicBase`/`gTimerBase` 映射依赖 Apple ADT `interrupt-controller`/`timer` 节点而 D22AP ADT 只有 `/arm-io/aic`），用 pinned XNU 与本仓源码 + pinned Linux `sm8150.dtsi` 做严格主机只读取证，给出 SM8150 GICv3 + ARM 架构定时器（`ARM_ARCH_TIMER`）最小接线机制、精确文件/符号边界与实施提案文本，并用双实现模型验证地址窗口与中断路由映射。**本卡不改任何现有代码/补丁/配置。**

## 一句话边界（硬约束）
只允许**新建** 2 个文件（均 `A` 状态）：`docs/gic-timer-route-analysis.md` 与 `tests/test_gic_timer_route_model.py`；**既有文件零修改、零删除**。不运行 `tools/xnu-tree sync/export/verify`，不 checkout 主仓 `research/` 缓存，不触碰手机/队列，不 push（只本地 commit 到本卡 `feat/T-M1-PRE-04` 分支），不合并 `main`。

## 已核实的取证入口与工具环境
- pinned XNU commit 以 `pins/xnu.toml [xnu]` 为准（当前 `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`）；bare 仓只读绝对路径 `/home/zengfan/文档/默认项目/k20pro/raphael-ios18/research/xnu/xnu.git`（worktree 内无此 gitignored 目录；仅 `git --git-dir=<路径> show/grep`，严禁写/fetch/checkout/gc）。
  - 本仓已打补丁后的有效 XNU 树可参考只读主仓 `kernel/worktree/tm205-xnu/`（若存在且与当前 8 补丁差异需说明；最可靠是同时读 pin 原文 + `kernel/patches/xnu-11215.81.4/` 相关 hunk 判断有效代码，报告里区分 pin 行号与补丁改动）。
- pinned Linux DTS：`pins/linux-reference.toml [mainline]` commit 与路径列表先读该文件核对。`raw.githubusercontent.com` 经本机代理常超时，拉取 `arch/arm64/boot/dts/qcom/sm8150.dtsi`（若 `#include "sm8150-qupv3.dtsi"` 或中断父节点外部引用需补充文件，一并下到 `/tmp` 本卡专属 `tempfile` 目录）优先用：
  `gh api -H "Accept: application/vnd.github.raw" "repos/torvalds/linux/contents/arch/arm64/boot/dts/qcom/sm8150.dtsi?ref=<mainline_commit>"`
  完成后删除 `/tmp` 临时文件并在证据记录清理确认。
- **文本格式红线**：
  - git 跟踪文件中**严禁出现 `/home/`、`/Users/` 绝对路径**（命令示例用 `<xnu-cache>` 占位）、废弃旧仓全名（`UniXNU-raphael-iOS18-K20Pro`、`UniXNU-raphael-next`）、私钥/序列号/MAC。
  - 报告与 Python 注释里引用 DTS 路径**统一写纯文本 `arch/arm64/boot/dts/qcom/sm8150.dtsi:行号`**（**不要写 `linux:mainline:...` 前缀**，以免 `tools/check` 的 pin 路径强校验报错）。Python 首行带模块 docstring 或 SPDX 注释。

## 必须回答的取证问题（每条给精确文件+行号出处，禁止无出处数字）
1. **pinned XNU 中断/定时器真实路径**：
   - `pexpert/arm/pe_identify_machine.c`（约 `:190-243`）映射 `gPicBase`/`gTimerBase` 的 ADT 查找条件（精确属性名/值，如 `name`/`device_type`/`interrupt-controller`/`timer` 查找键与 `reg` 解析函数）；
   - `pexpert/arm/pe_fiq.c`（`:15-176` 附近）与 `HAS_GIC_V3` 宏：若定义/不定义 `HAS_GIC_V3`，`pe_init_fiq`、`pe_fiq` 相关分发函数、`ml_get_pic_base`/`ml_get_timer_base`（或等价函数，按真实符号名 grep）分别编译成什么、链接需要哪些外部符号/函数（逐个列出符号名及本仓 `kernel.macho` 或补丁过滤表 `config/RAPHAEL.unavailable.exports` 中是否被过滤/缺失）；
   - `ARM_ARCH_TIMER`（`RAPHAEL.h` 已定义）下 `pe_arm_init_timer`（`pe_init.c` 约 `:246-273`）注册的真实 timer 回调/`empty_funcs`/`ml_init_timebase` 与 `rtclock_early_init` 依赖：`rtclock_early_init`/`timer_call_init` 会不会在 FIQ 未初始化时 panic/空指针自旋/读未映射 MMIO（读 pinned `osfmk/kern/clock.c`、定时器 machine 层源码给行号证据）；
   - 从 `main` 最新 XNU 补丁（含 `core/0001` RAPHAEL 配置）核对本机编译宏 `MACH_ASSERT`、`HAS_CLUSTER`、`HAS_GIC_V3` 的实际取值（给出 MASTER 文件/配置头出处）。
2. **SM8150 GICv3 与 arch timer 硬件事实（DTS 取证）**：
   - 从 pinned `sm8150.dtsi` 读 GIC 中断控制器节点（标签如 `intc` / `interrupt-controller@...`）：`compatible`（确认 GICv3 `arm,gic-v3`）、`reg` 各段地址与长度（`<#address-cells>`、`<#size-cells>` 决定 32/64 位单元宽度，按父总线 cells 准确解析出 GICD 与 GICR 各自基址与大小）、`#interrupt-cells`、`interrupt-controller` 属性；
   - timer 节点（`timer` / `arch-timer`）：`compatible`、PPI 中断列表（`<GIC_PPI ...>` 数值，`irq` 类型 1 vs SPI 0，各 timer 中断号：secure/non-secure phys/virt/hyp）；`timebase-frequency`（若 DTS 有，与已注入 ADT `19200000` 核对）。
   - 所有地址/中断号在 `boards/raphael/board.toml` 是否已存在记录（grep `[cpu]`/`[interrupt]`/`[timer]` 等）：**本卡不改 `board.toml`**，只在报告里指出哪些值可后续来源化进 `board.toml`（区分“已在 board.toml 有来源”与“仅来自 Linux DTS 待复核”）。
3. **最小接线方案（提案文本，不落盘代码）**：
   - 给出在不伪装 Apple AIC、不挂空桩的前提下，让 XNU 早期定时器/异常 FIQ 在 SM8150 工作的最小路径对比：例如 (a) 在 ADT 注入或 XNU 适配层提供合规 GICv3 描述与 `HAS_GIC_V3` 映射（分析 `pe_fiq.c` 的 GICv3 实现是否为完整 GICv3 驱动还是依赖 Apple GIC 寄存器偏移/魔改——读源码看 `pe_fiq.c` 用的寄存器偏移是否标准 GICv3 GICD/GICR 偏移！这点决定能否直接用！）；(b) 独立最小 GICv3 + arch timer PPI 驱动/胶水（模块归属 `platform` 或 `cpu`/`core-kernel`，接口对齐 XNU `pe_fiq`/timebase 注册入口）；
   - 明确推荐**单一最小机制**（含精确改哪些文件/函数、调用顺序、MMIO 映射在 TTBR0 `invalid_ttep` 前后用什么映射 API（`ml_io_map` 可用性依据）、与 `core-kernel`/`cpu`/`platform` 边界）；如果当前卡点仍在 `arm_vm_init` 之前，明确说明本方案在哪一阶段启用最合适、不干扰当前 `arm_vm_init` 单变量定位。

## 模型测试 `tests/test_gic_timer_route_model.py`（纯标准库 unittest，<5 秒，不读网络/`/tmp`/仓库外文件）
- 顶部命名常量逐个注释 pinned 文件+行号来源（DTS GICD/GICR 地址大小、PPI 号、page offset、ADT 节点属性长度常量等）。
- **双实现互验**：把 GICD/GICR MMIO 窗口偏移与寄存器地址计算、PPI/SPI 中断号（INTID）编码/解析、以及提案的 GIC 帧选择逻辑分别用**闭式模型**和**逐寄存器/逐字节区间参考模拟**两套独立函数实现；在边界输入矩阵（GICD/GICR 基址与页边界 ±4、GICR stride 与 redistributor index、PPI 0..31 与 SPI 32 边界、无效保留中断号/超范围 PPI、未对齐访问）上断言两实现逐项一致。
- 把报告中的核心结论用测试固化（例如 GICD/GICR 帧区间互不重叠且落在 DTS `reg` 范围内、PPI INTID 与 `GIC_PPI` 单元格编码映射正确、报告所推荐的启用路径输入前提满足/不满足时的行为断言）。
- **≥3 个模型变异负例**：通过参数开关或临时函数包装构造 3 种典型错误（如 (a) 把 PPI 中断类型单元格编码偏移误加 `32`（当成 SPI 加 32 基数），(b) GICR 基址漏加 `page_index * page_size` 或 frame offset 用错帧距，(c) `gPicBase` MMIO 长度按 GICD 长度而非 redistributor 窗口算导致区间重叠判定错误）——固定保证受影响的测试输入点，断言变异输出与参考模型不同或触发预期异常（`self.assertNotEqual` / `with self.assertRaises`），不得靠语法错误冒充抓缺陷。

## 验证、证据与交付
- 新文件先 `git add`（未跟踪文件 `tools/check` 静态扫描不到）后跑干净系统环境门禁：
  `env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/home/zengfan TMPDIR=/tmp LANG=C.UTF-8 LC_ALL=C.UTF-8 ./tools/check` 全绿；同环境跑 `python3 -m unittest -v tests.test_gic_timer_route_model`、`python3 tools/tasks validate --check-board`、`python3 tools/evidence --check`。
- 证据归档到 `/home/zengfan/文档/默认项目/k20pro/调试记录/2027-01-01-gic-timer-route-analysis/`（`README.md`、`结论.md`、脱敏 `commands.txt`（路径用 `<repo>`/`<wt>`/`<tmp>` 占位）、`logs/` 测试输出、DTS/pinned 源码关键行摘录、临时下载清理确认）；若写 `evidence.json`：`date="2027-01-01"`、`topic="gic-timer-route-analysis"`、无 `/home/`，用主仓 `tools/evidence`（先 `--help`）校验无新增 warning（基线 2 条历史 warning）。清理 `/tmp` 下载临时目录。
- 本地 git commit（message `docs: analyze SM8150 GICv3 and arch timer routing` ≤80 字符，正文写 pin/DTS 来源 commit 与行号、验证结果、未测项），不 push、不合并 `main`。
- 工作纪律：只在你的 worktree（主控派发提示词给出绝对路径）工作，WorkBuddy Bash 无 workdir 参数，每次 Bash 先 `cd <worktree>`；不碰其它 worktree/主仓；不改任务卡状态/`TASKS.md`/`STATUS.md`/`tests/test_tasks_board.py`。

## 最终返回报告格式
```text
任务：T-M1-PRE-04
结果：完成 / 阻塞 / 失败
提交：<commit sha 与分支 feat/T-M1-PRE-04>
验证：<模型测试数、变异负例结果、./tools/check 测试数、validate/evidence 结果>
证据/产物：<2 个新建文件路径、证据目录路径、GICD/GICR 基址与 PPI 关键事实、最小接线核心结论一句话>
未测/遗留：<未落代码/未真机验证、open items>
```
