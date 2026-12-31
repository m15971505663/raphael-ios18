# T-M1-PRE-02 — PRE-MORTEM B1 physmap 对齐越界风险的主机证明/证伪模型（不改 XNU/board.toml）

- **状态**：done
- **依赖**：无（纯主机静态源码核对 + 确定性算术模型；在 retry-10 真机运行前并行预研，不修改任何 XNU 补丁、配置或硬件默认路径）
- **证据**：实现提交 `ff8e08876f6bd1339c67b53b5b4d52ac678ed5a8` + 主控 review 笔误修正 `7a746e5`（仅报告表格中 `G` 的 hex 少写一个 0 改为 `0xD58000`），经主控 `--no-ff` 合并入 `main`（恰好 2 个新文件 `docs/physmap-alignment-analysis.md` 与 `tests/test_physmap_padding_model.py`，既有文件零改动）。主控独立复核：pinned `arm_vm_init.c`/`proc_reg.h`/`vm_param.h` 源码与宏值逐行核对一致，本仓 7 个补丁无 diff 改 `arm_vm_init.c`；实测 retry-10 原始内核 Mach-O（sha256 `590949c0…`）确认 `__PRELINK_TEXT` `vmsize=0` 被跳过、`segLOWEST = __TEXT vmaddr = 0xfffffe0007004000`，`boot/darwin/src/darwin_xnu.c:151` 确认 `topOfKernelData` 为物理地址；主控另写**逐行照抄 pinned C 语句的 C ground-truth 程序**独立跑全部 65536 个页对齐 slide，得到 `fail=65504 / ok=32`、`max_ov=0x1ffc000`、`min_pos_ov=0x4000` 与报告反例完全一致，闭式公式与 C 差值在 65536 个 slide 零偏差；并对报告第 5 节补丁提案在宽 `R` 矩阵（含 L1 边界带）×全部 65536 slide 验证 `assert` 越界 0 次且 `ROUND_L1(physmap_end) <= VM_MIN_KERNEL_ADDRESS`。合并后干净 `main` 上 `./tools/check`（900 tests across 70 modules，含模型 13 单测与 4 个变异负例）、`tools/evidence --check`、`tools/tasks validate --check-board` 全过。证据归档 `调试记录/2026-12-31-physmap-alignment-analysis/`。
- **未测/遗留**：**判决为确认边界缺陷**（RAPHAEL 16K、`ARM_LARGE_MEMORY=1`、`XNU_MONITOR=0` 下，`G < 32 MiB` 时除 `slide ≡ gPhysBase (mod 32 MiB)` 的 32 个 slide 外全部越过 `physmap_end`；retry-10 暂定几何 `G=0xD58000 < 32 MiB`，越界范围 `[0x4000, 0x1FFC000]`）。当前 CI `RELEASE` 无 `MACH_ASSERT`（`assert.h:155` 空宏）不会在该行直接 panic，但 `physmap_end` 与实际映射边界不一致（消费者含 `copyio`/`pmap`/`lowGlo`）；DEVELOPMENT/DEBUG 会在 `arm_vm_init.c:1637` panic。本卡未改 XNU/`board.toml`；补丁提案（`physmap_align_pad` 同步加入 `physmap_l1_entries` 分子与 `physmap_end`）已文本给出并经主机验证，**须待 retry-10 真机单变量结果后由主控另立任务经 `tools/xnu-tree` 正式落补丁并跑 L3 CI**，真机 `memSize`/`topOfKernelData` 待实测复算。
- **目标**：针对 `docs/PRE-MORTEM.md` B1 标记的“高优先宿主风险”（pinned `osfmk/arm64/arm_vm_init.c` 在 `ARM_LARGE_MEMORY && !XNU_MONITOR` 下计算 `physmap_end` **没有**加 `PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE` 对齐 padding，而 `arm_vm_physmap_slide` 滑动与非 `ARM_LARGE_MEMORY` 分支不同），用 **pinned XNU 源码 + 本仓实际生效补丁后的代码 + 配置宏定义**做严格的主机侧证明或证伪：在 `RAPHAEL` 配置（16 KiB 页、`ARM_LARGE_MEMORY` 与 `XNU_MONITOR` 的实际取值以 pinned 配置头/MASTER 为准）下，`temp_ptov_table`/`physmap` 构建循环是否会越出 `physmap_end` 或触发源码里的 `assert(temp_ptov_table[last].va+len <= physmap_end)`（及相邻边界断言），并给出推导公式、数值包络和最小修复提案文本（**只写提案，不实际改 XNU**）。
- **一句话边界**：只新建 1 份分析报告 + 1 个纯 Python 标准库模型/测试文件；零修改任何既有文件，不改 `kernel/patches`、不改 `board.toml`、不改 `config`、不跑 `tools/xnu-tree export/sync`、不接触真机。

## 已核实的源码与输入获取方式（主控刚在本机验证可用）

1. **pinned 上游 XNU bare 仓（只读使用，绝不写/改）**：
   - 主仓缓存 bare git 目录在 shell 绝对路径 `/home/zengfan/文档/默认项目/k20pro/raphael-ios18/research/xnu/xnu.git`（worktree 的 `research/xnu/` 没有该 gitignored 目录；用绝对 `--git-dir` **只读**执行 `git --git-dir=<上述路径> show d4514f0bc1d3f944c22d92e68b646ac3fb40d452:osfmk/arm64/arm_vm_init.c`，不运行 `fetch`/`checkout`/`gc`，不碰 `.lock` 文件）。主控已实测该 bare 仓含 commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452` 且 `git show` 可读文件。
   - git 跟踪文件（报告和 Python）里**禁止出现 `/home/` 绝对路径**；报告里写 `pins/xnu.toml [xnu] commit d4514f0bc1d3f944c22d92e68b646ac3fb40d452 的 osfmk/arm64/arm_vm_init.c` 以及相对文件路径+行号，命令示例写成 `git --git-dir=<xnu-cache> show <pin>:<path>`（`<xnu-cache>` 占位符，测试 `tools/check` 不会把占位符当绝对路径；注意别写 `/home` 子串）。
2. **必须同时核对本仓补丁后的有效代码（不能只看上游 pin 就下结论）**：
   - 当前 `kernel/patches/xnu-11215.81.4/` 中至少有 `core/0001-...patch` 与 `core/0004-...patch` 触及 `arm_vm_init.c`（主控 grep 发现这两个补丁文件名匹配 `arm_vm_init`）。你必须只读检查所有匹配补丁的 diff hunk（`grep -rn "arm_vm_init" kernel/patches/` 全查一遍），确认它们**是否改动了 `physmap_base`/`physmap_end`/`temp_ptov_table`/`arm_vm_physmap_slide` 相关代码行**：
     - 若未改这些行，证明并写明“上游 pin 的该段行号在本仓打补丁后保持不变（给出补丁 hunk 位置不重叠的证明）”；
     - 若有改动，则以应用补丁后的有效代码为准建模，并在报告中同时给上游行号与补丁 diff 位置。如需临时完整打补丁源码，可在 `tempfile` 临时目录用 `git clone --shared --no-checkout <bare路径> <tmpdir>` 后 checkout pin 并按顺序 `git apply` 相关补丁到临时目录分析（**只在你自己的 `/tmp` 临时目录操作，绝不改主仓 `kernel/patches` 与 `research/xnu` bare 仓**），用完清理。
3. **主控已核对的上游关键行（pin `d4514f0b`，执行时再读上下文复核行号与宏条件）**：
   - `arm_vm_init.c:1885-1930` 附近（`#if defined(ARM_LARGE_MEMORY)`）：
     `physmap_l1_entries = ((real_phys_size + ARM64_PHYSMAP_SLIDE_RANGE) >> ARM_TT_L1_SHIFT) + 1;`
     `physmap_base = VM_MIN_KERNEL_ADDRESS - (physmap_l1_entries << ARM_TT_L1_SHIFT);`
     `physmap_slide = early_random() & ARM64_PHYSMAP_SLIDE_MASK & ~((uint64_t)PAGE_MASK);`
     `assert(physmap_slide < ARM64_PHYSMAP_SLIDE_RANGE);`
     `physmap_base += physmap_slide;`
     随后 `#if XNU_MONITOR ... #else` 分支里：
     - `!XNU_MONITOR` 且 `ARM_LARGE_MEMORY`：`static_memory_end = phystokv(args->topOfKernelData); physmap_end = physmap_base + real_phys_size;`（**无 padding**）；
     - `!XNU_MONITOR` 且 `!ARM_LARGE_MEMORY`：`physmap_end = physmap_base + real_phys_size + (PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE);`（注释 `// worst possible case for block alignment`）。
   - 继续往下读 `arm_vm_init.c`（约 `1930`–`2100` 与 `:1513-1538` 的 `arm_vm_physmap_slide`、以及 `:1610` / `:1637` 附近的 `temp_ptov_table` 构造与 assert）：把**实际分配/填充 `temp_ptov_table` 条目的循环代码**逐行读懂（怎么按 `physmap_slide` / block offset 生成条目、`PTOV_TABLE_SIZE` 是多少、`temp_ptov_table` 数组静态定义多大、断言具体比较什么），这才是证明是否越界的直接依据，不能只盯着 `physmap_end` 一行。
   - 配置宏事实来源（必须给出精确文件与行号，禁止凭经验假设取值）：
     - `config/MASTER.arm64.raphael`（在 `kernel/setup` 或 `xnu-tree` 补丁树配置引用链里——先 grep `kernel/patches/`、`kernel/setup/` 找到 `MASTER.arm64.raphael` 的实际来源 patch/文件并读出它如何 `include` `MASTER.arm64`、定义了哪些宏；`ARM_LARGE_MEMORY` 是否在 `MASTER.arm64` 对 arm64 定义、`XNU_MONITOR` 在 `MASTER.arm64.raphael` 是 0 还是未定义，都必须从 pinned 文本取证）；
     - `osfmk/arm64/proc_reg.h` 或 `machine/` 头中 `ARM_TT_L1_SHIFT`、`ARM_TT_TWIG_SIZE`、`PTOV_TABLE_SIZE`、`PAGE_MASK`（16K 页粒度下确认 `ARM_16K_TT_L2_SIZE` 等实际值），`VM_MIN_KERNEL_ADDRESS`、`ARM64_PHYSMAP_SLIDE_RANGE`、`ARM64_PHYSMAP_SLIDE_MASK`（可能在 `osfmk/arm64/vm_param.h`、`osfmk/mach/arm/vm_param.h` 或 `arm_vm_init.c` 顶部——用 grep 在 pin 树里找真实定义行）。
     - 用 `git --git-dir=<bare> grep -n "<宏名>" <commit> -- osfmk config` 可在 bare 仓上直接只读搜索，比逐个文件名猜快得多（主控提示：`git --git-dir=<bare> grep ... <commit>` 是只读 git 对象搜索，不需要 checkout！）。
4. **本机内存输入与定位**：
   - `boards/raphael/board.toml` `[memory]` 当前内容（主控已读）：`physical_ram = "bootloader-reported"`、`xnu_owned_size = "0xbe000000"`，其来源标注 `xnu_owned_size` 来自 `spec:docs/ARCHITECTURE.md#A.1`（**暂定值，不是已证真机 `real_phys_size`**），物理 RAM 窗口线索见 `pins/linux-reference.toml` mainline pin `arch/arm64/boot/dts/qcom/sm8150.dtsi`（若本机无该 Linux 源码 checkout，可只按 `board.toml` 的 `xnu_owned_size` 与 `docs/ARCHITECTURE.md` A.1 节写的内存窗口范围作为**输入参数域**建模，不必联网拉 DTS——报告注明真机 `real_phys_size` 以 bootloader 传入/真机读取为准）。
   - 读 `docs/ARCHITECTURE.md` §A.1（约 609–640 行）确认内存窗口描述，报告里明确区分“由本机暂定参数证明的结论”与“覆盖任意合法 `(real_phys_size, physmap_slide)` 参数域的通用结论”。

## 范围（只允许新建以下 2 个文件，既有文件零修改）

1. 新建 `docs/physmap-alignment-analysis.md`（中文分析报告）：
   - 顶部注明任务 `T-M1-PRE-02`、pin commit、宏取证来源（文件+行号列表，列出 `ARM_LARGE_MEMORY` / `XNU_MONITOR` / `PTOV_TABLE_SIZE` / `ARM_TT_TWIG_SIZE` / `ARM_TT_L1_SHIFT` / `ARM64_PHYSMAP_SLIDE_RANGE` / `ARM64_PHYSMAP_SLIDE_MASK` 的实际值或宏表达式与出处）；本仓补丁对 `arm_vm_init.c` 相关段影响的核对结论。
   - 把 pinned 源码里 `physmap_base`/`physmap_end`/`temp_ptov_table`/`arm_vm_physmap_slide` 的相关控制流用中文伪代码准确复述（标明对应的源码起止行号），明确循环里每一页/每一 twig 的 VA 边界如何计算。
   - **严格证明或证伪**：
     - 推导最坏情况下 `temp_ptov_table` 最后一个条目结束 VA（或最高被写入索引）与 `physmap_end`（及数组声明容量）的关系公式；
     - 解释 `XNU_MONITOR=1` vs `0`、`ARM_LARGE_MEMORY=1` vs `0` 各分支 padding 差异为什么存在（结合源码注释 `worst possible case for block alignment` 与 `arm_vm_physmap_slide` 的 `ROUND_TWIG`/对齐逻辑）；
     - 给出覆盖全部对齐 slide 的解析边界结论（**不能只靠随机采样就说“已证明”**：用数学极值/单调性或按整除同余类做有限精确完备枚举——如果 slide 按 16K 页对齐且范围有限，可以先证明同余周期或单调分段结构，再给出完备推导；若做有限全量枚举，给出枚举总步数与起止范围使证明可复核）。同时列出在本机暂定 `real_phys_size`/`xnu_owned_size` 参数下的数值结果（`physmap_l1_entries`、`physmap_end - physmap_base`、最坏越界字节数或安全余量字节数）；
     - 明确最终判决三选一并给出标题级结论：**(1) 确认在 RAPHAEL 配置下可触发越界/assert（给最小触发反例参数与推导）；(2) 确认在 RAPHAEL 配置下不会触发（给完整证明与适用前提，如 `real_phys_size` 满足什么不等式）；(3) 在部分参数域触发、本机暂定参数安全/危险（给精确不等式分界）**。不要用模糊措辞含糊带过。
   - **最小补丁提案（仅文本，未落盘）**：如果确认存在真实缺陷或防御缺口，给出针对当前 pin（行号与上下文准确对应）的最小 diff 草案文本（包在代码块里标 `text` 或 `diff`——注意 `tools/check` 不解析 md 里的 diff，但报告文本里不要含 `/home/` 或旧仓全名），说明它与 `!ARM_LARGE_MEMORY` 分支已有 `PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE` 语义的一致性、对 `physmap_l1_entries` 是否也需同步加项的影响（如果增大 `physmap_end` 而不增大 `physmap_l1_entries` 会不会导致 `physmap_base` 计算或页表分配不同步——必须分析这一致性，不能盲目只加一行加法！）。如果证明无缺陷，则明确写“无需补丁”并反驳旧补丁思路在 16K/`ARM_LARGE_MEMORY` 下多余的理由。
   - 末尾写清对 `T-M1-16` retry-10 的关系：本卡不改任何代码，retry-10 继续使用已固定 sha256 的镜像；若结论是需补丁，建议由主控在 retry-10 结果之后单独经 `tools/xnu-tree` 立卡实施。

2. 新建 `tests/test_physmap_padding_model.py`（纯 Python 标准库 unittest + 参数化纯函数模型，`-B`/普通运行均通过，不读 `/tmp` 或外部私有文件、不联网）：
   - 把建模所需源码常量以命名常量写在测试/模型顶部并注释精确来源（文件+行号）；提供纯函数如 `physmap_layout(real_phys_size, slide, ...)` 返回 `physmap_base`（相对或绝对整数）、`physmap_end`、模型推导出的 PTOV 末端 VA/最大条目索引、断言是否触发与越界量；再提供独立参考实现（用直接模拟源码循环的方式而不是复用闭式公式——**闭式公式 + 逐页循环参考实现双实现互验**，这能抓闭式推导写错！）；
   - 测试项至少覆盖：
     - 配置常量与注释出处的内部一致性检查（例如 `PAGE_MASK == (1 << PAGE_SHIFT) - 1`、slide 对齐为 `PAGE_SIZE` 倍数、slide 范围与 mask 关系）；
     - **完备性/代表性边界测试**：在关键 `real_phys_size` 边界（`0`、页大小 ± 页、twig/block 大小 ± 页、`xnu_owned_size` 值附近、2 GiB/4 GiB 页表 L1 跨槽边界等）× slide 全部同余代表点/极端点（`0`、最小非零页、mask 末尾、`SLIDE_RANGE - PAGE_SIZE` 等）上断言闭式模型与逐页循环参考模型**逐项结果完全一致**（两个独立实现互验）；若 slide 离散全空间有限（比如步数 ≤ 几百万次内可在数秒内跑完），直接做**全量 slide 枚举**与参考实现比对并记录枚举次数；
     - 具体断言在报告中所述结论分支下的预期行为（若结论为“特定参数会触发 assert”，测试必须包含至少一个具体反例参数断言 `assert_triggered is True` 和越界字节数 >0，以及一个安全参数断言不触发；若结论为“RAPHAEL 配置全域安全”，则测试断言在全域测试点上 `assert_triggered is False` 且 `max_end_va <= physmap_end`）；
     - **≥3 个模型变异负例测试（证明测试能抓计算缺陷）**：通过参数开关或临时替换函数包装构造 3 种典型建模错误（例如 (a) 按上游 `!ARM_LARGE_MEMORY` 分支错误地给 `ARM_LARGE_MEMORY` 分支加 padding（用变异 wrapper 让 `physmap_end` 加上 `PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE`），(b) 把 `+1` 的 `physmap_l1_entries` 项漏掉（`physmap_base` 差一个 L1 步长），(c) 把 slide 页对齐掩码去掉（slide 未页对齐））——断言这些变异模型要么与源码参考实现产生不同输出（被互验测试断言抓出非零差异），要么触发测试内的一致性检查抛出/失败；写法上用 `self.assertNotEqual(变异模型(...), 参考模型(...))` 或调用测试校验函数 `with self.assertRaises(...)` 明确验证差异确实存在（若某变异参数恰好不受影响，必须选**保证受影响**的具体测试输入点并在测试里固定该点）；
   - 测试运行时间控制在合理范围（例如 <10 秒，`./tools/check` 全量加时不明显膨胀；若全量枚举超过 10 秒，把全量枚举放成解析周期约简后的精确完备证明测试 + 抽样大域测试，报告说明约简依据）。

## 非目标 / 红线

- **零修改任何既有文件**：只允许新建 `docs/physmap-alignment-analysis.md` 与 `tests/test_physmap_padding_model.py` 两个文件（`A` 状态）。不改 `kernel/patches/`、`kernel/subsystems/`、`config/`、`boot/`、`boards/raphael/board.toml`、`docs/ARCHITECTURE.md`、`docs/PRE-MORTEM.md`、`docs/STATUS.md`、任何任务卡/`TASKS.md`/`SUBSYSTEMS.md`、`tests/test_tasks_board.py` 或其它测试文件。
- 不运行 `tools/xnu-tree sync/export/verify`（它们会写临时/缓存或工作树，本卡只需要 `git --git-dir=<bare> show` / `git --git-dir=<bare> grep` 只读读对象）；不在主仓 `research/xnu/` 里 checkout 或写文件；临时 clone/解包若需要只在 `/tmp` 自己的临时目录并在结束前清理。
- 不接触手机、不调用 `tools/device`、不跑 `fastboot`/`adb`；不复制旧仓补丁代码（旧仓补丁号只可作为 PRE-MORTEM 线索背景，公式与 diff 必须从当前 pinned 源码独立推导撰写）。
- 不 push（本卡无 push 授权，本地提交即可），不合并 `main`。
- git 文本不含 `/home/`、`/Users/`、废弃旧仓全名（`UniXNU-raphael-iOS18-K20Pro`、`UniXNU-raphael-next`）、sudo 口令、私钥、序列号/MAC；Python 首行加 `"""..."""` 或 `# SPDX-License-Identifier: BSD-2-Clause-Patent`。新文件先 `git add` 再跑 `./tools/check`。

## 验收

- [x] `git diff --name-only main...HEAD` 恰好只有 2 个新文件：`docs/physmap-alignment-analysis.md`、`tests/test_physmap_padding_model.py`（均 `A`）；`git status --porcelain` 干净。
- [x] 报告给齐所有建模常量的 pinned 文件+行号出处、`ARM_LARGE_MEMORY`/`XNU_MONITOR` 在 RAPHAEL 配置下的实际取值证据、本仓补丁不影响/影响该段的核对结论、明确的三分支判决结论与数学推导，以及（如需修复）兼顾 `physmap_l1_entries`/`physmap_base` 一致性的最小补丁提案文本。
- [x] `python3 -m unittest -v tests.test_physmap_padding_model` 全过：闭式模型与逐页源码参考实现互验一致、结论边界断言成立、≥3 个建模变异负例确认能被测试抓出差异。
- [x] 新文件 `git add` 后 `./tools/check` 全绿；`python3 tools/tasks validate --check-board` 通过；`python3 tools/evidence --check` 通过。
- [x] 证据归档工作区 `调试记录/2026-12-31-physmap-alignment-analysis/`（`README.md`、`结论.md`、脱敏 `commands.txt`、`logs/` 测试输出与源码关键段行号摘录；若写 `evidence.json`：`date`=`"2026-12-31"`、`topic`=`"physmap-alignment-analysis"`，并用主仓 `tools/evidence --check --evidence-dir` 验证 OK 且无新增 warning）。临时目录已清理。

## 工作目录与报告纪律

- 只在 worktree `/home/zengfan/文档/默认项目/k20pro/worktrees/T-M1-PRE-02`（分支 `feat/T-M1-PRE-02`）工作，每次 `shell` 显式传 `workdir`；`read`/`edit`/`write` 用该 worktree 绝对路径。不碰主仓 checkout 和其它并行 worktree（`T-M3-PRE-05`、`T-M3-PRE-06`、`T-FW-07`）。
- 完成后本地提交（`tasks: ` 不对，代码/分析用 `kernel: ` 或 `docs: `——用 `kernel: add physmap alignment host proof model` ≤80 字符，正文写动机/来源 pin 与行号/验证命令结果/未测项），不 push、不合并 `main`。
- 返回固定报告：`任务 / 结果 / commit sha / 验证命令与结果（含枚举规模与 3 个变异负例结果） / 证据路径 / 核心结论摘要（会越界还是安全、适用不等式） / 未测与遗留`。
