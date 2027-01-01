# T-M1-PRE-10 — 早期页表空闲池 tt_entry_free 几何、VM_PAGE_WAIT 与可抢占性根因取证

- **状态**：doing
- **依赖**：无（服务 `T-M1-16` M1 主线 `pmap_startup` 卡点；纯主机只读源码/二进制/配置取证 + 模型测试，不合观测分支、不触机）
- **证据**：待子 Agent 交付后在本地提交验收合并入 `main` 时由主控填写合并 commit、测试数与证据路径。
- **未测/遗留**：纯主机静态与模型分析，不含 L5 真机验证；由主控后续在观测分支以单变量实验验证正式修复机制。
- **目标**：基于 pinned XNU（`d4514f0b`，bare 仓只读 `git show`/`grep`）与本仓补丁/构建配置/已有 `kernel.macho` 反汇编，精确回答 `exp24-pvtrace` 暴露的机制：为什么在 `pmap_startup` 偷 `vm_pages` 数组第 ~120 次页映射时进入 `pmap_tt_allocate` 的 `pmap_pages_alloc_zeroed` 循环并死等。产出 `docs/pmap-early-tt-alloc-analysis.md` 与配套模型测试 `tests/test_pmap_early_tt_model.py`（只新建这 2 个文件，不改任何既有文件）。

## 必须查清的 4 个具体问题（引用文件+行号+条件编译取值依据）
1. **页表空闲池容量与来源**：`pmap->tt_entry_free`（`pmap_tt_allocate:3624` 优先弹出的链）和全局 `free_tt_list`/`free_tt_count` 分别在哪个函数、哪一行被初始化、预填了多少个页表页/子表？`pmap_tt_deallocate` 归还路径与消耗路径有哪些？结合 RAPHAEL 页参数（`ARM_PAGE_SIZE`/`PAGE_SIZE`/`ARM_TT_L2_SIZE`/`pt_attr_page_size`/`leaf_level`/`ARM_PARAMETERIZED_PMAP` 在 `RAPHAEL.h`/`board_config.h`/`Makefile` 中的实际取值）说明为何 `pmap->tt_entry_free` 会在 `vm_pages` 偷内存映射约 120 个 16 KiB 页（约 1.9 MB 虚拟地址跨度）时耗尽（是池本身很小，还是 `map_addr` 落在不同 L2 块/未映射区导致频繁消耗？）。
2. **`virtual_space_start` 的预映射 L3 覆盖几何**：`arm_vm_init.c` 中 `pmap_bootstrap(vstart)` 的 `vstart` 来源、`init_ptpages` 在 `:2009`、`:2157`、`:2163` 三次调用各自覆盖的虚拟地址区间与 `TRUE/FALSE` 参数语义（L3 页表是否已建还是只建 L2 表项）、`ROUND_L1`/`ARM_TT_L1_SIZE` 数值；以及本分支 `ml_io_map`（`io_map` pre-KMEM 分支每次 `virtual_space_start += round_page(size)` + `pmap_map_bd`）与 `pmap_steal_memory` 如何推进 `virtual_space_start`（说明本实验因色带/计数器 `ml_io_map` 对 `virtual_space_start` 的推移量，以及正式无观测代码下 `virtual_space_start` 的预期位置）。判断 `map_addr` 在第 ~120 次迭代为何使 `pmap_pte(pmap, v)` 返回 `PT_ENTRY_NULL`（是跨出了 `init_ptpages` 建好的 L3 区，还是 `pmap_pte` 对 L2 block 描述符返回 NULL？读 `pmap_pte` 源码给出确切原因）。
3. **`VM_PAGE_WAIT` 与 `pmap_is_preemptible()` 在此刻的真值**：读 `osfmk/vm/vm_resident.c` 的 `vm_page_wait` 完整函数体（`vm_page_free_count` 与 `vm_page_free_target` 初值/设置位置、`assert_wait`/`thread_block` 调用），说明在 `kernel_bootstrap` 尚未切到 `kernel_bootstrap_thread`、调度器未启动时走到 `VM_PAGE_WAIT` 的具体行为（死等事件/自旋/panic 断言）。同时追踪从 `arm_init` 到 `vm_page_bootstrap`→`pmap_startup` 路径上所有 `enable_preemption()`/`disable_preemption()`/`mp_disable_preemption`/`preemption_count` 写入点，确定 `pmap_is_preemptible()`（`pmap_data.h:1778` 和 `pmap_internal.h` 相关实现）在 `pmap_tt_allocate` 被调用时刻的精确布尔值（由此确定死等发生在 `pmap_pages_alloc_zeroed` 内部的 `while (vm_page_grab()==NULL) VM_PAGE_WAIT()` 还是 `pmap_tt_allocate` 外层 `VM_PAGE_WAIT()`）。
4. **正式根因修复机制建议（禁止症状补偿）**：对比 pinned XNU 原生 ARM64 引导契约（`pmap_steal_memory` 设计预期映射在已建页表的物理 aperture 窗口内？还是 `tt_entry_free` 在标准路径有足够预填？），给出最小、有源码/规格依据的根因修复方案（例如修正引导链/布局使 `virtual_space_start` 落在已建页表区、或在页表池耗尽前由既有静态分配路径提供页表页、或修正错误的 `xnu_owned_size`/physmap 参数），明确哪些参数有出处、能消除根因而非绕过检查；列出该修复若合 `main` 应改的具体文件与需要的主机测试断言。

## 范围与纪律
- 工作位置：专属 worktree `/home/zengfan/文档/默认项目/k20pro/worktrees/T-M1-PRE-10`（分支 `feat/T-M1-PRE-10`，基于本地 `main`）。只新建 `docs/pmap-early-tt-alloc-analysis.md` 和 `tests/test_pmap_early_tt_model.py` 两个文件。
- pinned XNU bare 仓路径可通过本机 `/tmp/xnu-cache-T-M1-43/xnu.git` 只读访问（`git --git-dir=... show/grep`，**严禁写该 bare 仓**）；如 `/tmp` 缓存不存在，使用本 worktree `tools/xnu-tree sync <临时目录>`（放在 `/tmp` 私有临时目录）。也可只读参考已有 CI 内核 `/tmp/overnight-km-exp22-e86a77c/kernel.macho` 与 `/tmp/overnight-km-exp23-0a9b64a/kernel-macho/kernel.macho`（不存在则跳过反汇编核对）。
- 模型测试必须可失败（用 C 或 Python 数值/状态模型断言页表消耗与池大小关系、preemption 分支选择，至少 1 个变异/错误假设反例测试能失败），不得读取私人绝对路径文件作为测试依赖。测试/文档文本不得含 `/Users` 或 `/home/zengfan`（用 `<REPO>`/`<XNU_BARE>` 等占位）。
- 不修改任务卡状态、不改 `TASKS.md`/`STATUS.md`/`SUBSYSTEMS.md`/`test_tasks_board.py`，不 push `main`（**授权普通 push `origin feat/T-M1-PRE-10`** 跑 `host.yml` CI 供主控核对），不碰手机、队列或其它 worktree。
- 本地跑 `./tools/check` 全绿 + `python3 tools/tasks validate`（注意主仓他人状态与本分支无关，validate 默认即可）。
- 证据写 `<worktree>/artifacts/pre10-pmap-tt/`（gitignored；含 README 与检查摘要，保留 worktree 供主控合并验收，完成后确保 `git status` 干净）。
