# T-M1-PRE-07 — `arm_vm_init` MMU/physmap/PTOV 后段几何与前置条件主机模型

- **状态**：done
- **依赖**：无（纯主机只读源码与模型取证，服务 `T-M1-16` 主线跨过 `early_random` 后在 `arm_vm_init` 后段的预判排雷）
- **证据**：实现提交 `8aed6fbf1ca5448660f64f70bef0b2d1f9b22ad3`（分支 `feat/T-M1-PRE-07`，kimi-k3.2-flash 子 Agent 本地提交未 push），经主控 `--no-ff` 合并入本地 `main`（merge commit `8fe17544197b905c2a1d765242cfe63b13e5c151`）。严格 2 个新增文件（`docs/arm-vm-init-mmu-analysis.md`、`tests/test_arm_vm_init_mmu_model.py`），既有文件零改动。主控独立复核白名单与门禁全绿，`evidence` 基线 2 条历史 warning 无新增。定量结论：在 guard 未含 `T-M1-39` pad 的 8 补丁内核（`XNU_MONITOR=0`、`ARM_LARGE_MEMORY=1`、16K 页）下，以 `real_phys_size=0xbe000000`、`physmap_l1_entries=2` 计算，`ROUND_L1(physmap_end)` 在 `physmap_slide` 全 1GB 区间（含最大页对齐 slide `0x3fffc000`）恒等于 `VM_MIN_KERNEL_ADDRESS`（0x400000000）——L1 槽位 0 处 `0x3fffffffc0000000` 起始的 physmap 窗口远端恰与 `VM_MIN` 边界相接、不与 `VM_MIN` 重叠，解释了 `exp10-seed` 真机 `arm_vm_physmap_init` 及整个 `arm_vm_init` 全部通过。
- **未测/遗留**：纯主机预研模型卡，未改代码/补丁/manifest、未真机验证；`arm_vm_prot_init` 的 `__ARM_KERNEL_PROTECT__` / TrustCache 分支风险在当前 exp10 内核上已被真机证伪（b2 idx5 亮），若后续更换内核配置（如开启 kernel protect 或更大 `real_phys_size` 跨 L1 边界）需按报告条件重新评估；证据 `调试记录/2027-01-01-arm-vm-init-mmu-analysis/`；未 push `main`。
- **目标**：对照 pinned XNU 与本仓 `core/0001..0006`（以及 guard 观测 `core/0007`）中 `arm_vm_init` 在 `physmap_slide`（`early_random` 之后）到函数返回的完整代码路径，计算 RAPHAEL 16K/`ARM_LARGE_MEMORY` 参数下 `physmap_base`/`physmap_end`/`ROUND_L1(physmap_end)`/`VM_MIN_KERNEL_ADDRESS` 几何关系、PTOV 页表构建与 TTBR0 切换/`pmap_bootstrap`/`ml_io_map` 前置条件，评估 guard 观测分支（未带 `T-M1-39` physmap padding 补丁）是否会在 PTOV/页表阶段溢出或 panic，给出下一轮色带判读手册与最小处置提案文本。**本卡不改任何代码/补丁/配置。**

## 一句话边界（硬约束）
只允许**新建** 2 个文件（`A` 状态）：`docs/arm-vm-init-mmu-analysis.md` 与 `tests/test_arm_vm_init_mmu_model.py`；**既有文件零修改、零删除**。不运行 `tools/xnu-tree`（也不 sync/export/verify），不 checkout/fetch 主仓 `research/`（对 `/home/zengfan/文档/默认项目/k20pro/raphael-ios18/research/xnu/xnu.git` bare 仓只允许 `git --git-dir=... show/grep` 只读）；不碰手机/`tools/device`/`fastboot`/`adb`/队列；不合并 `main`、**不 push**（仅本地 commit 到 `feat/T-M1-PRE-07`）。

## 背景与已核实事实（主控提供）
- XNU 链式重定位（`T-M1-40`）修复后，真机已通过 `ml_parse_cpu_topology`；`exp9-armvm`（插桩 commit `8e1eaf2`，`core/0007` 内 `arm_vm_init` 各检查点位置可直接在 `../worktrees/overnight-m1-guard/kernel/patches/xnu-11215.81.4/core/0007-add-overnight-arm-init-checkpoint-bars-for-m1-window.patch` **只读**查看，严禁修改该 worktree）显示 `arm_vm_init` 入口格 `band2 idx0` 已亮、`early_random()` 后 `band2 idx1` 未亮，已另立 `T-M1-42` 处理 `random-seed`。
- 本卡着眼于 **`early_random()` 成功返回之后**：一旦 `T-M1-42` 真机验证跨过 `early_random`，`band2 idx1..7`（低 VA）与 `band1 idx2..5`（`ml_io_map`）将按代码顺序依次尝试点亮。
- `feat/overnight-m1-guard` 的 8 个补丁是 `link/0001`、`core/0001..0006`、插桩 `core/0007-add-overnight-arm-init-checkpoint-bars-for-m1-window.patch`，**不包含** `main` 上 `T-M1-39` 的 `core/0007-reserve-physmap-twig-alignment-padding-in-l1-range.patch`（physmap_align_pad）。而 `main` 的 `T-M1-39` 模型测试 `tests/test_physmap_padding_model.py` 和文档 `docs/physmap-alignment-analysis.md` 可只读参考（不要修改它们，也不要重复照抄已有测试，聚焦 `arm_vm_init` 后段控制流与 guard 内核实际参数）。

## 取证入口与文本红线
- pinned XNU bare 仓只读：`git --git-dir=/home/zengfan/文档/默认项目/k20pro/raphael-ios18/research/xnu/xnu.git show d4514f0bc1d3f944c22d92e68b646ac3fb40d452:osfmk/arm64/arm_vm_init.c`（以及 `arm_vm_init.h`、`pmap`/`vm_parameters.h`、`proc_reg.h` 等被引用头文件）；`core/0001..0006` 补丁文本在**主仓** `/home/zengfan/文档/默认项目/k20pro/raphael-ios18/kernel/patches/xnu-11215.81.4/`（只读，确认哪些补丁影响 `arm_vm_init` 相关宏、PTOV、`pmap_bootstrap` 或 `xmaxmem`）。
- 本仓配置来源（只读）：`boards/raphael/board.toml`（`xnu`/`memory`/`boot` 相关小节、`xnu_owned_size`/`mem_size` 等，写明精确小节与键名）、`boards/profiles/*.toml`、`kernel/patches/xnu-11215.81.4/` 中 config/`MASTER`/`RAPHAEL.h` 补丁、`docs/physmap-alignment-analysis.md`、`docs/early-console-options-analysis.md`（`T-M1-PRE-03` 已核实 TTBR0 切 `invalid_ttep` 与 `ml_io_map` 可用窗口）。
- **文本格式红线**：git 跟踪文件文本严禁含 `/home/`、`/Users/`（命令示例用 `<xnu-bare>`/`<repo>` 占位）、废弃旧仓全名（`UniXNU-raphael-iOS18-K20Pro`、`UniXNU-raphael-next`）；引用文件写纯文本 `<path>:<行号>`（仓库内路径用相对路径），绝不写 `linux:mainline:` 或 `xnu:` 拼接前缀以免触发 pin 路径强校验。Python 首行 SPDX 或 docstring。新文件先 `git add` 再跑门禁。

## 必须回答的取证问题（逐条给文件+行号/小节键名，无证据标 open-item）
1. **RAPHAEL 实际宏与参数取值表**：`PAGE_SIZE`/`ARM_PGBYTES`/`ARM_TT_L1_SIZE`/`ARM_TT_L1_SHIFT`/`ARM_TT_TWIG_SIZE`/`PTOV_TABLE_SIZE`、`ARM_LARGE_MEMORY`、`XNU_MONITOR`、`__ARM_KERNEL_PROTECT__`、`KERNEL_INTEGRITY_KTRR/CTRR`、`KASAN`、`VM_MIN_KERNEL_ADDRESS`/`VM_MAX_KERNEL_ADDRESS`、`ARM64_PHYSMAP_SLIDE_RANGE`/`MASK`——逐项给出在 RAPHAEL 编译配置下是启用还是未启用及证据来源（patch/config 文件行号；若某个宏只能由 `darwin-xnu-build` 编译参数决定且仓内无直接证据，写明证据边界并用分支覆盖两种取值）。`arm_init` 传给 `arm_vm_init` 的 `xmaxmem`（或 `memory_size` 参数）在本仓/上游的来源与当前数值、`args->memSize`/`memSizeActual` 在 `boot/device/layout.py` 中的赋值（只读引用行号）。
2. **physmap 与 L1 槽位几何（guard 未含 `T-M1-39` pad）**：逐步推导 `physmap_l1_entries` 初值（上游 `arm_vm_init.c:1895`）、`physmap_base`（`VM_MIN_KERNEL_ADDRESS - (physmap_l1_entries << ARM_TT_L1_SHIFT)`）、加 `physmap_slide` 后的 `physmap_base`（slide 最大 `ARM64_PHYSMAP_SLIDE_RANGE - PAGE_SIZE`）、`physmap_end`（`physmap_base + real_phys_size` 在 `!XNU_MONITOR` 分支，核对 `XNU_MONITOR` 两个分支）、`static_memory_end`/`dynamic_memory_begin`、`ROUND_L1(physmap_end)` 是否可能超过 `VM_MIN_KERNEL_ADDRESS` 或与内核静态映射区重叠；给出最坏/典型 slide 数值表，明确指出**不带 pad 的 guard 内核在 PTOV/`init_ptpages` 覆盖范围上相比 `main` 的差异与风险等级**（若模型证明在本机 `real_phys_size` 下多余 L1 槽/边界不会触碰 `VM_MIN` 或仅在特定 slide 概率触发，给出精确触发条件与概率区间计算依据）。
3. **`b2(2)` 之后各里程碑的 panic/assert 与映射窗口**：
   - 按有效代码顺序盘点 `init_ptpages`（`alloc_ptpage` 的页来源在 TTBR0 切换前后是否有效）、`vm_set_page_size`、`arm_vm_prot_init`（在 RAPHAEL 是否空操作或写保护寄存器）、`arm_vm_physmap_init`（PTOV 条目循环如何消费 `physmap_l1_entries`/`temp_ptov_table`，若存在 `PTOV_TABLE_SIZE` 表上限断言写出精确条件）、`set_mmu_ttb_alternate`/`ml_enable_monitor`（RAPHAEL 是否编译）/`set_mmu_ttb(invalid_ttep)`、`:2184..2333` 过渡区（为什么 `ml_io_map` 在 `pmap_bootstrap` 前不可用）、`pmap_bootstrap` 内断言、动态区与 heap 区 L3 页表循环、`patch_low_glo_static_region`、`enable_preemption` 的前置条件与可能卡死点。
   - 输出一份**下一轮真机色带判读对照表**：列出 `band2 idx1..7` 与 `band1 idx2..5` 每一格亮/灭组合对应的代码区间含义，以及“`arm_vm_init` 已返回但 `band0 idx5`（`bar_io(5)`）未亮”的两种区分判据（如何用已有色带或下一次最小改动区分 `ml_io_map` 绘制失败与后续卡死，只给建议不落地代码）。
4. **最小处置提案（仅文本）**：若发现 guard 内核几何存在真实风险或确定会命中某 panic 分支，给出最小单变量验证建议（例如优先把 `main` 的 `T-M1-39` physmap 补丁干净重编号/cherry-pick 到观测分支的方式建议，或临时固定 `physmap_slide=0` 的单变量诊断实验建议与利弊比较），强调正式修复优先、避免长期偏离上游。

## 模型测试 `tests/test_arm_vm_init_mmu_model.py`（纯标准库 unittest，离线 <5 秒）
- 顶部命名常量注释精确来源文件与行号/配置键。
- **双实现互验**：实现 RAPHAEL `arm_vm_init` physmap/L1/PTOV 窗口模型——一套用闭式公式计算 `physmap_l1_entries`、`physmap_base`、`physmap_end`、`ROUND_L1` 与 L1 索引范围；另一套用逐 L1 槽位（或离散 L1 区间列表）步进模拟器枚举实际被页表项覆盖的 VA 区间集合，对多组合法/临界 `real_phys_size` 与全部关键边界 slide（`0`、对齐边界 `±PAGE_SIZE`、最大 slide、报告找出的风险 slide）断言两模型区间覆盖与越界判定完全一致。
- **参数/门控核对断言**：测试读取仓库内相对路径的只读文本（如 `kernel/patches/` 中相关补丁或 `docs/physmap-alignment-analysis.md` 用 `Path(__file__).resolve().parents[1]` 定位）核对模型使用的至少 4 个关键常数/宏表达式确实出现在源码证据中（不要硬编码断言成永真，核对真实子串）。
- **≥4 个模型变异负例**：用 `assertNotEqual` 或 `with self.assertRaises` 在固定保证受影响的输入点断言能抓出差异（例如：① 漏加 `physmap_align_pad` 到 `physmap_end`；② `ROUND_L1` 误按 2MB 对齐代替 L1 size；③ slide 未对齐到 `PAGE_SIZE` 时闭式模型未做 mask 而参考模型做了或反之；④ 把 L1 覆盖区间上界误用开闭区间错位导致漏掉最后一页）。运行时间 <5 秒，不读网络、`/tmp` 或仓库外私有文件。

## 验证、证据与交付
- 新文件先 `git add` 再跑干净系统环境（不传 `dangerouslyDisableSandbox=true`）：
  `env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/home/zengfan TMPDIR=/tmp LANG=C.UTF-8 LC_ALL=C.UTF-8 ./tools/check` 全绿（基线 1034 tests / 81 modules + 本卡新模块与测试数）；同环境跑 `python3 -m unittest -v tests.test_arm_vm_init_mmu_model`、`python3 tools/tasks validate --check-board`、主仓 `python3 tools/evidence --check`（先用 `--help` 确认 `--evidence-dir` 参数后校验本卡证据目录无新增 warning，基线 2 条）。
- 证据归档 `/home/zengfan/文档/默认项目/k20pro/调试记录/2027-01-01-arm-vm-init-mmu-analysis/`（`README.md`、`结论.md`、脱敏 `commands.txt`（`<repo>`/`<wt>`/`<tmp>` 占位）、`logs/` 测试输出与源码关键行摘录；若写 `evidence.json`：`date="2027-01-01"`、`topic="arm-vm-init-mmu-analysis"`、无 `/home/`）。提交前 `git status --porcelain` 干净。
- 本地 commit（message `docs: model arm_vm_init physmap and MMU phase gates` ≤80 字符），**不 push、不合并 main**。绝不改任务卡状态行、`TASKS.md`、`STATUS.md`、`tests/test_tasks_board.py`。只在指定 worktree（`/home/zengfan/文档/默认项目/k20pro/worktrees/T-M1-PRE-07`，分支 `feat/T-M1-PRE-07`）工作，每次 Bash 先 `cd` 进去自检，Read/Write 用绝对路径。

## 最终返回报告格式
```text
任务：T-M1-PRE-07
结果：完成 / 阻塞 / 失败
提交：<commit sha 与分支 feat/T-M1-PRE-07>
验证：<模型测试数与变异负例、./tools/check 测试数与模块数、validate/evidence 结果>
证据/产物：<2 个新建文件路径、证据目录路径、guard 未含 pad 的几何风险定量结论、色带判读表要点、最小处置建议一句话>
未测/遗留：<纯主机模型未落代码/未真机验证、open-item 清单>
```
