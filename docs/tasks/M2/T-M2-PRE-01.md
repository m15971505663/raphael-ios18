# T-M2-PRE-01 — PRE-MORTEM D2 UFS >4G DMA 与 CAP_64AS 主机取证证明与补丁提案（不改驱动源码）

- **状态**：done
- **依赖**：无（纯主机只读源码取证 + 确定性数学/地址边界模型；在 M1 `T-M1-16` retry-10 真机运行期间并行预研，不修改 UFS 驱动源码、`board.toml`、`daily`/`recovery` 或任何 XNU 补丁）
- **证据**：实现提交 `1fac530369aedcac49d8efbc85798fd0d0c66a4c`经主控 `--no-ff` 合并入 `main`（恰好 2 个新文件 `docs/ufs-dma-above4g-analysis.md` 与 `tests/test_ufs_dma_boundary_model.py`，驱动及既有文件零改动）。主控独立复核：三点 diff 白名单与 `git status` 干净、无 `/home/` 敏感串；亲自核对 pinned XNU `iokit/Kernel/IOLib.cpp:869-878` `physicalMask = (0xFFFFFFFF ^ alignMask)` 与 `IOBufferMemoryDescriptor::inTaskWithPhysicalMask` 实现以及 `iokit/IOKit/IOLib.h:248,254-262` `physicalAddress` deprecated 说明与 `IOFreeContiguous(void *, vm_size_t)` 签名；独立复跑 `tests.test_ufs_dma_boundary_model` 16 项全过（双实现互验 + 6 个变异负例）与 `evidence --check`（无新增 warning）；worktree（921 tests）与合并后 `main`（935 tests / 73 modules）`./tools/check` 均全绿。证据归档 `调试记录/2026-12-31-ufs-dma-above4g/`。
- **未测/遗留**：`CAP_64AS` 即 Linux `MASK_64_ADDRESSING_SUPPORT`（bit24，`0x01000000`）；`CAP_64AS=0` 时各描述符/基地址安全上限均为 32 位 `0xffffffff`。当前驱动未读取/门控 `CAP_64AS`、未显式校验块末字节 `<4G`、UTRL 高低 32 位回读但 UTMRLBA 无回读，且 `dma_alloc` 后失败路径与 backend 均无 `dma_free` 释放回调（`xnu_dma_alloc` 不对齐分支也未 `IOFreeContiguous` 泄漏）；现状仅靠 `IOMallocContiguous` 内部 `physicalMask` 实现细节隐式限制低 32 位（非驱动显式契约，且其参数已标 deprecated）。推荐后续实施卡补“backend `CAP_64AS` 门控块末字节 `<4G` 校验 + `dma_free` 回调（`IOFreeContiguous` 匹配尺寸）”，本卡未改 `daily`/`recovery`/`debug` 共用的 UFS 驱动代码以保护 retry-10 单变量基线；须在 retry-10 结果后、M1 UFS 根挂载验证前另立卡实施并过主机测试与 L3 CI。未接触真机。
- **目标**：针对 `docs/PRE-MORTEM.md` D2（UFS `CAP_64AS` 64 位寻址支持与 DMA 物理地址 ≥4 GiB 风险），对当前 UFS 驱动代码里**所有硬件可见 DMA 地址/描述符字段**逐一核对 UFSHCI 字段宽度与 Linux pinned `ufshcd` 在 `CAP_64AS` 0/1 下的处理，给出哪些路径在 `CAP_64AS=0` 且 DMA 物理地址 ≥4 GiB 时会出错的严格判决、最小防护/分配约束方案对比与可直接落卡的补丁提案文本（**只写提案，不改驱动文件**），并用双实现互验的主机模型测试证明边界条件与溢出安全。
- **范围**：**只允许新建 2 个文件**（`A`）：`docs/ufs-dma-above4g-analysis.md` 与 `tests/test_ufs_dma_boundary_model.py`；**既有文件零修改**。
- **非目标**：不改 `drivers/soc/sm8150/ufs/**`、不改 `boards/raphael/board.toml`、不改 XNU 补丁或 `kernel/subsystems/`、不做真机 UFS 挂载测试、不进入任何 `daily`/`recovery` 代码路径。

## 已核实的仓库代码事实与取证入口（主控已在 `main` 实读核对）

1. **本仓 UFS 驱动 DMA 代码现状（行号基于当前 `main`，worktree 内请先复核行号再引用）**：
   - `drivers/soc/sm8150/ufs/src/sm8150_ufs_backend.c`：
     - `ufs_make_operational`（约 `:537-604`）：写 `UTRLBA`（`0x50`）与 `UTRLBA_H`（`0x54`）、`UTMRLBA`（`0x70`）与 `UTMRLBA_H`（`0x74`）——**注意 `_H` 高 32 位寄存器确实被写了**（`(uint32_t)(utrl_pa >> 32)` 等），并做了 low+high 回读校验（约 `:591-600`）。不要像旧摘要那样误以为只写了低 32 位，必须自己读源码核实 `_H` 在 `CAP_64AS=0` 时的硬件语义（保留位写非零值是被忽略、报错还是允许？以规范/pin 源码证据或 open-item 标注）。
     - `sm8150_ufs_backend_init`（约 `:610-685`）：读取 `SM8150_UFS_REG_CAPABILITIES` 存入 `state->capabilities`，提取 `nutrs`/`nutmrs`（约 `:647-658`），**没有提取或判断 64 位寻址能力位**；随后调用一次 `state->hw.dma_alloc(..., state->dma_size, &dma_va, &dma_pa)`（约 `:666`）分配**一整块连续 DMA 内存** `state->dma_pa`，仅检查非零、对齐与 `dma_pa > UINT64_MAX - state->dma_size` 加法溢出（约 `:671-673`），**未检查 `<4 GiB` 也未结合 `CAP_64AS`**。
     - DMA 布局在 `drivers/soc/sm8150/ufs/include/sm8150_ufs_backend.h:180-195` 附近：UTRL、UTMRL、UCD、bounce buffer 等全部位于这同一个 `state->dma_pa` 分配块内的固定偏移（`SM8150_UFS_DMA_UTRL_OFFSET`/`UTMRL_OFFSET`/`UCD_OFFSET`/`BOUNCE_OFFSET`/`DMA_SIZE` 等——自己读头文件核实全部偏移与大小宏值并列表）。
     - UTRD / PRDT 构造（`ufs_read_chunk` 约 `:776-845`，以及 `ufs_write_chunk` 从约 `:876` 起——**读+写两条路径都必须查**）：`ufs_put_le64(utrd + 16u, ucd_pa)` 写 UTRD DW4/DW5（UCD 基地址低/高 32 位）；PRDT 条目 `ufs_put_le64(prdt + 0u, bounce_pa)` 后接 `ufs_put_le32(prdt + 8u, 0u)` 和 `ufs_put_le32(prdt + 12u, bytes - 1u)`（PRD 条目布局：8 字节地址 + 4 字节保留 + 4 字节长度？务必读 `sm8150_ufs_backend.c` 与 `include/sm8150_ufs_backend.h` 注释及 UFSHCI `ufshci.h` 里的 PRDT struct 定义核对精确字节偏移和字段宽度！）。另外 grep `utmrl` 看任务管理（UTMRL）描述符是怎么填的、地址字段写几字节。
   - `drivers/soc/sm8150/ufs/src/sm8150_ufs_xnu_glue.c:101` 起 `xnu_dma_alloc`：调用 `IOMallocContiguous((uint64_t)size, SM8150_UFS_UTRL_ALIGN, &physical)`，只检查返回指针与 `physical` 的对齐与 `physical != 0`（读完整函数看失败时是否 `IOFreeContiguous`、有没有记录大小供释放、有没有任何物理上限约束）。同时读 `xnu_dma_flush`/`xnu_dma_invalidate` 的实现（怎么刷 cache、传入的地址范围是什么）以及 `sm8150_ufs_xnu.c`/`sm8150_ufs.c` 中是否有其它 DMA 分配点（grep `IOMalloc` / `dma_alloc` / `DMA` 整个 `drivers/soc/sm8150/ufs/` 和 `drivers/common/` 存储相关代码确认闭包）。
   - UFS 子系统 manifest `kernel/subsystems/storage/manifest.toml`（或 UFS 所在 manifest，`ls kernel/subsystems/` 查一下）：确认 UFS 模块在哪些 profile 启用（读 `boards/raphael/modules.toml` 确认 UFS 模块在 `daily`/`recovery`/`debug` 的列表），这就是本卡**只写提案不改驱动**的原因（保护 M1 retry-10 单变量基线）。
   - `boards/raphael/board.toml` `[memory]`（`physical_ram = "bootloader-reported"`、`xnu_owned_size = "0xbe000000"` 及来源注释）与物理 RAM 起始地址（grep `board.toml` 中 `0x80000000` 或 memory 相关字段；`docs/ARCHITECTURE.md` §A.1 约 609–640 行也有内存窗口说明）。用 Python 精确计算 `base` 到 `base + size` 的物理地址范围与 `4 GiB = 0x100000000` 的交叠字节数，明确标注 `xnu_owned_size` 是 `spec:docs/ARCHITECTURE.md#A.1` 暂定值而非已证真机 `memSize`，结论对任意 `real_phys_size` 按区间公式给出。

2. **pinned Linux 参考源码（只读下载到 `/tmp` 临时目录，用完删除，绝不提交源码或大段拷贝）**：
   - `pins/linux-reference.toml [mainline]`：repo `https://github.com/torvalds/linux`，tag `v6.12`，commit `adc218676eef25575469234709c2d87185ca223a`。
   - 下载方式（不可变 commit raw URL）：`curl -fsSL --max-time 30 https://raw.githubusercontent.com/torvalds/linux/adc218676eef25575469234709c2d87185ca223a/<path> -o /tmp/<本卡专用临时目录>/<basename>`。
   - 下列文件均已列入 `pins/linux-reference.toml [mainline] paths`（可放心引用，且**在报告里写纯文本 `<path>:<line>`，不要写成 `linux:mainline:<path>` 格式以免触发 `tools/check` 对 `linux:mainline:` 引用串的列表校验**，尤其不要引用未列在 `paths` 里的路径时带 `linux:mainline:` 前缀）：
     - `include/ufs/ufshci.h`
     - `include/ufs/ufs.h`
     - `include/ufs/ufshcd.h`
     - `drivers/ufs/core/ufshcd.c`
     - `drivers/ufs/host/ufs-qcom.c`（及 `include/ufs/ufs_quirks.h`）
   - 必须精确取证的问题（每个结论附文件+行号+关键原文小片段引用）：
     a) **能力位定义**：64 位寻址支持位在 `ufshci.h` 里的**精确宏名、位号/掩码值与行号**（验证 PRE-MORTEM 说的 `CAP bit24` 是否与 pinned `ufshci.h` 一致——以 pinned 头文件为准，若 bit 号不同或宏名不同如实纠正）；`CAPABILITIES` 寄存器偏移宏一并核对。
     b) **`CAP_64AS` 控制哪些字段**：在 `ufshci.h` 中找出 UTRD（UTP Transfer Request Descriptor）、UTMRD（UTP Task Management Request Descriptor）、UCD 基地址、PRDT 条目（PRD table entry）的 `struct` 定义与字段类型（`__le32` 还是 `__le64`、字节偏移多少）。在 `ufshcd.c` 中 grep `64AS` / `dma_mask` / `dma_set_mask` / `dma_coerce` / `utrd` / `prd` / `ucd` 相关行，核实：Linux 在 `CAP_64AS` 为 0 与 1 时分别怎么设置 DMA mask、UTRD 的 UCD 地址高 32 位 DW5 写不写、PRDT 条目地址高 32 位写不写、UTMRL 基地址 `_H`（UTMRLBAU）写不写。
     c) **`_H` 寄存器（UTRLBAU/UTMRLBAU）在 `CAP_64AS=0` 时的地位**：`ufshci.h` 注释/宏和 `ufshcd.c` 寄存器写入处如何对待它们？本仓驱动无条件写 `_H` 且非零时，在 `CAP_64AS=0` 下是“硬件忽略高 32 位从而 UTRL 仍须 `<4G`”还是“规范保留写入导致行为未定义/拒绝”——给出 pinned 证据；若 pinned 头文件无法证明硬件对保留高位写入的行为，明确标为 UFSHCI spec open-item 并说明为什么“整个 DMA 分配块 `<4G` 或按 `CAP_64AS` 门控”能同时规避该不确定性。
     d) **UFSHCD/UFSHCI 版本差异**：`board.toml` 或 `sm8150_ufs_backend.c` 里有没有 UFSHCI 版本要求（`VERSION` 寄存器值 / UFSHCI 2.x/3.x）？一并记录来源。

3. **pinned XNU 分配 API 取证（只读 bare git，不 checkout、不 fetch、不运行 `tools/xnu-tree`）**：
   - XNU pin commit：读 `pins/xnu.toml` `[xnu].commit`（当前为 `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`，执行时以文件值核对）。
   - 主仓只读 bare git 路径：`/home/zengfan/文档/默认项目/k20pro/raphael-ios18/research/xnu/xnu.git`（worktree 内 `research/xnu/xnu.git` 不存在，用主仓这个绝对路径只读 `git --git-dir=... show <commit>:<path>` / `git --git-dir=... grep -n <pattern> <commit> -- iokit osfmk bsd`；只读命令，不加 lock/写操作）。
   - 查清楚：(a) `IOMallocContiguous` 的定义/实现（grep `IOMallocContiguous` 在 `iokit/` 下）以及它**有没有限制物理地址 `<4G` 的能力**（签名只有 size/alignment/pphysical 指针——读它的实现确认底层怎么分配）；(b) pinned XNU 里有没有公开的物理地址掩码分配接口（如 `IOMemoryDescriptor::withPhysicalMask`、`IODMACommand`、`withOptions` 的 physical mask 选项等，grep `withPhysicalMask` / `kIOMemory...` / `physicalMask` 找到确切类/方法/头文件行号与参数语义），并评估它在当前 UFS 驱动 `hw->dma_alloc(ctx, size, &va, &pa)` 回调签名下能否直接落地（`hw->dma_alloc` 回调不带约束参数，是否需改 `module.json`/`sm8150_ufs_backend.h` 或仅在 `xnu_dma_alloc` 内部调用带 mask 的 API——提案里给出最小改动面分析）。
   - **git 跟踪文本里绝对禁止写 `/home/` 或 `/Users/` 绝对路径**：报告中 XNU 路径一律写成 `pins/xnu.toml [xnu] commit d4514f0... 的 <repo相对路径>:<行号>`，示例命令写 `git --git-dir=<xnu-cache> show <commit>:<path>`。

## 分析交付要求（写入 `docs/ufs-dma-above4g-analysis.md`）

1. 顶部列任务 ID `T-M2-PRE-01`、Linux pin `adc218676...`、XNU pin、本仓驱动文件清单与精确行号表。
2. **DMA 地址字段完整盘点表**：把本仓 UFS 驱动硬件可见的每一个地址值（UTRL 基地址 low/high、UTMRL 基地址 low/high、UTRD UCD 地址 DW4/DW5、UTMRD（若实现）地址字段、PRDT 数据缓冲地址（读/写两条路径））逐行列出：代码位置（文件:行号）、写入宽度与函数（`put_le32`/`put_le64`/位掩码）、对应 `ufshci.h` struct 字段与字节偏移、`CAP_64AS=0` 时合法性判定（分类：确定 `<4G` 限制 / 确定 64 位可用 / open-item 需 UFSHCI 规范原文确认并给保守假设）。**不允许漏掉写路径或 UTMRL**。
3. **触发条件与影响证明**：
   - 给出使 `dma_pa` 分配块或其中某偏移（`bounce_pa = dma_pa + SM8150_UFS_DMA_BOUNCE_OFFSET`、`ucd_pa = dma_pa + SM8150_UFS_DMA_UCD_OFFSET`）越过 `4 GiB` 的具体充分条件（以块跨度 `[dma_pa, dma_pa + dma_size)` 表示：跨 4G 边界条件 `dma_pa <= 0xffffffff` 且 `dma_pa + dma_size - 1 >= 0x100000000`，以及整块高于 4G 条件 `dma_pa >= 0x100000000`——用精确闭区间端点，不犯 `pa + size` off-by-one）。
   - 区分两个独立子问题：(A) 当 `CAP_64AS=1` 时，本仓驱动写 64 位 UCD/PRDT 地址与 `_H` 基地址是否就已安全（还是 PRDT/其他字段另有 32 位限制？以取证为准！）；当 `CAP_64AS=0` 时哪些字段被截断或违规。(B) 截断后的后果（如 UCD 或 bounce 高 32 位被控制器忽略/驱动写了但控制器只取低 32 位 → DMA 读写到错误的低 4G 物理地址 → 数据损坏/命令超时/污染内核内存），为什么这是“静默写错内存”级别风险而不只是 IO 报错。
4. **最小修复提案对比与推荐（仅文本 diff/代码块，不改驱动文件）**：
   - 对比至少 3 个方案并给出明确单一推荐：
     - 方案 1：backend `init` 在 `dma_alloc` 后、`dma_flush`/寄存器编程前检查“若 `!(capabilities & CAP_64AS)` 且 `dma_pa` 分配块末字节 `> 0xffffffff`（含跨 4G 边界块）则走失败清理路径释放 DMA 内存并返回明确错误状态码”——分析优点（不依赖分配器新 API、不假设 IOMalloc 总在低 4G、直接防止控制器写错低地址）与局限（分配器可能总返回高地址导致 probe 失败而非可靠降级到低 4G）。
     - 方案 2：在 `xnu_dma_alloc`（或 backend DMA 分配回调契约）把物理上限约束为 `<4G`（基于 pinned XNU 取证到的 `withPhysicalMask` / `IODMACommand` 等真实 API 给出具体 XNU 侧实现草案文本；若 pinned XNU 无简单 mask 分配 API 如实说明，不要编造 API 名或参数！）。分析该方案在 `CAP_64AS=0` 与 `CAP_64AS=1` 下是否可统一使用（若统一限定 `<4G` 是否既简单又保守合规？评估对性能/可分配性的影响）。
     - 方案 3（可选对比）：同时做 `CAP_64AS` 门控 64 位描述符字段写入 + `<4G` 分配约束的组合，说明何时需要、何时属于过度设计。
   - 推荐方案必须给出**精确到文件/函数/插入位置/错误码/释放路径（`IOFreeContiguous` 大小参数必须与 alloc 一致——检查现有释放代码！）的 diff 提案文本**（diff 文本里的上下文行必须与当前真实源码匹配），并列出**现有 UFS 主机测试文件**（先在 `tests/` 和 `drivers/soc/sm8150/ufs/` 下找到真实存在的 UFS backend 测试文件并引用其 fake `dma_alloc`/`hw` 注入结构体名称——例如测试如何注入自定义 `dma_pa`）在后续实施卡中应新增的测试用例清单（fake `dma_pa` 设为 `0x100000000`、`0xffffffff - size + 2` 跨 4G、`0xffffffff - size + 1` 恰好末字节 `0xffffffff` 边界、`CAP_64AS=1` 高地址放行或按推荐策略处理等具体参数与预期返回码）。注意：本卡**不修改**那些测试文件，只在提案里写测试设计。
   - 说明与 `T-M1-16` retry-10 的关系：本卡纯分析零驱动改动；若 retry-10 后续要挂载 UFS 根卷（`core/0003`/`0005`），建议主控在 retry-10 结果明确后优先立实施卡落地 UFS `<4G`/`CAP_64AS` 防护再进 M1 根挂载验证（把先后顺序建议写清楚，供主控裁决）。

## Python 模型与测试 `tests/test_ufs_dma_boundary_model.py`（只允许新建这一个代码文件）

- 纯 Python 标准库 `unittest`，运行不访问网络、不读 `/tmp` 或仓库外文件、不依赖下载的 Linux 源码（模型所需常量如页大小/对齐、布局偏移/大小、`CAP_64AS` 掩码值从源码取证后以命名常量写在文件顶部并逐行注释精确来源文件与行号——只写数值常量与出处，不写 `/home/` 路径、不写 `linux:mainline:` 前缀）。
- 提供**两套相互独立的模型实现**：
  - 实现 1（闭式区间谓词 `dma_block_within_32bit(pa, size)` + 地址字段评估函数 `evaluate_fields(cap_64as, dma_pa, offsets...)` 闭式公式）；
  - 实现 2（显式区间/页粒度地址枚举参考模型：按 4 KiB 页步进枚举 `dma_block` 覆盖的物理页以及各描述符字段实际写入的 32/64 位地址值，逐字段检查是否超过该字段在 `CAP_64AS=0` 下的最大可表示地址，返回逐字段违规集合）。
  - 测试在覆盖边界的参数网格（`dma_pa` 取 `0`、`0x1000`、`0xffffffff - size` 邻域 ±多组页偏移、`0x100000000` 邻域、`0x100000000 - 0x400` 跨边界偏移、`UINT64_MAX - size` 溢出邻域，及多个 `dma_size` 值）× `cap_64as ∈ {0, 1}` 上**逐项断言两套模型输出完全一致**（溢出输入要求模型显式识别为 `overflow` 而非回绕成合法低地址——用 Python 大整数与模拟 C 64 位回绕参考对比，证明 C 实现必须做前置溢出判断）。测试规模控制在 5 秒内跑完。
- 断言报告关键结论：例如 `cap_64as=0` 时给定跨 4G 块的具体参数下模型输出哪些字段违规/违规物理地址等于被截断的低 32 位地址（给具体 hex 数值断言）；`dma_pa + size - 1 == 0xffffffff` 恰好贴边为安全、`dma_pa + size - 1 == 0x100000000` 为跨 4G 不安全（在 32 位限制语义下）。
- **≥3 个模型变异负例测试**（用变异 wrapper/参数化错误开关构造错误模型，断言 `assertNotEqual(变异输出, 正确模型输出)` 或对测试校验函数 `assertRaises`）：
  1. 只检查起始地址 `pa <= 0xffffffff`、漏掉末字节 `pa + size - 1`（漏抓跨 4G 块——选一个起始 `<4G` 但末端 `>=4G` 的具体输入断言差异）；
  2. 用 `(pa & 0xffffffff)` 截断后地址代替真实物理地址去判断 `<4G`（截断永远 `<4G` 导致所有高地址都被误判安全——给具体 `pa >= 4G` 输入断言差异）；
  3. 模拟 C `uint64_t` 无前置保护的 `pa + size` 溢出回绕（取接近 `UINT64_MAX` 的具体输入，断言回绕结果与正确溢出拒绝结果不同）。
- 测试首行加模块 docstring，说明能抓到的缺陷（抓 off-by-one 4G 边界、跨 4G 块、截断掩盖、uint64 回绕、模型与字段清单不一致等）。

## 范围与非目标红线（复核）

- **只允许新建 `docs/ufs-dma-above4g-analysis.md` 和 `tests/test_ufs_dma_boundary_model.py` 两个文件**；既有文件零改动（`git diff --name-status main...HEAD` 恰好 2 个 `A`）。不改 `drivers/`、`kernel/`、`boards/`、`runtime/`、`docs/PRE-MORTEM.md`、任何任务卡状态/`docs/TASKS.md`/`docs/STATUS.md`/`docs/SUBSYSTEMS.md`、`tests/test_tasks_board.py` 或任何其它测试文件。
- git 跟踪文本不含 `/home/`、`/Users/`、废弃旧仓全名（`UniXNU-raphael-iOS18-K20Pro`、`UniXNU-raphael-next`）、序列号/MAC/私钥；Python 加 `"""..."""` 首行 docstring（仓库现有 Python 测试风格可参考 `tests/test_physmap_padding_model.py`——读它开头看 SPDX/docstring 惯例并保持一致）。新文件先 `git add` 再跑 `./tools/check`。
- 不接触手机、不调用 `tools/device`、不运行 `fastboot`/`adb`、不绑定 UDP 5140；不合并 `main`、**不 push**（仅本地 commit 到 `feat/T-M2-PRE-01`）、不打 tag。
- 下载到 `/tmp` 的 Linux raw 文件放在本卡专用临时子目录（如 `tempfile.mkdtemp(prefix="t-m2-pre-01-")`），完成后删除并确认目录不存在，在证据里记录清理结果；不修改 `research/xnu` bare 仓与共享 `inputs/`。
- 只读 `research/xnu/xnu.git` 时不要触发 `git gc`/`fetch`，不删除或改动任何 `.lock` 文件。

## 验证与验收

- `python3 -m unittest -v tests.test_ufs_dma_boundary_model`（全过，含双实现互验与 ≥3 变异负例）；
- 新文件 `git add` 后 `./tools/check` 全绿；
- `python3 tools/tasks validate`（或 `--check-board`，若 `--check-board` 因并行期主仓改动报非本卡问题，如实记录输出并保证本分支 `git diff` 未触碰 `TASKS.md`）、`python3 tools/evidence --check`；
- `git diff --name-status main...HEAD` 恰好 2 个 `A`，`git status --porcelain` 干净；
- 证据目录 `/home/zengfan/文档/默认项目/k20pro/调试记录/2026-12-31-ufs-dma-above4g/`（`README.md`、`结论.md`、脱敏 `commands.txt`、`logs/`（unittest、check、关键源码行号摘录与 pin commit 记录、临时下载与清理记录）；若写 `evidence.json`：`date`=`"2026-12-31"`、`topic`=`"ufs-dma-above4g"`，不含 `/home/`，并在主仓运行 `python3 tools/evidence --check --evidence-dir /home/zengfan/文档/默认项目/k20pro/调试记录` 验证无新增 warning）。

## 工作目录与返回格式（WorkBuddy 子代理适配）

- 只在你的专属 worktree `/home/zengfan/文档/默认项目/k20pro/worktrees/T-M2-PRE-01`（分支 `feat/T-M2-PRE-01`）工作。**注意 WorkBuddy 的 Bash 工具没有 `workdir` 参数**：每条 shell 命令都必须以 `cd /home/zengfan/文档/默认项目/k20pro/worktrees/T-M2-PRE-01 && ` 开头（或用 `git -C <worktree>` / 绝对路径）；所有 read/edit/write 工具一律传该 worktree 下的绝对路径。严禁在主仓或其它并行 worktree（`T-M3-PRE-07`、`T-M1-PRE-03`）里写文件。
- 本地提交说明 `docs: analyze UFS above-4G DMA and CAP_64AS boundary`（≤80 字符），正文写动机、pin 与源码行号来源、验证命令与结果、未测项；不 push。
- 完成后最终回复只输出固定结构：
  - 任务：`T-M2-PRE-01`
  - 结果：完成 / 阻塞 / 失败
  - 提交：commit sha 与分支名
  - 验证：单测数、双实现互验规模、3+ 变异负例结果、`./tools/check` 测试数、evidence 校验结果
  - 证据/产物：2 个文件路径、证据目录路径、核心判决摘要（哪些字段在 `CAP_64AS=0` 受限、推荐方案一句话）
  - 未测/遗留：open items（如 UFSHCI 规范原文未覆盖项）与未合并 `main` 说明
