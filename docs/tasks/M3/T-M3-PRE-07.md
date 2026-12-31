# T-M3-PRE-07 — B1 gpu-core 自研 IOVA 区间分配器与 ArmSmmu4KPaged 纯 C 桥接核心（debug-only）

- **状态**：done
- **依赖**：T-M3-PRE-03, T-M3-PRE-05（均已完成并合入 `main`：`ArmSmmu4KPaged` MIT 核心已 vendor 进 `gpu-core` 并通过 L3 CI；`sm8150_gpu_core` 单环调度器已在 `debug` profile）
- **证据**：功能提交 `bec9da934e49c806ac28e5cfcf789cd28b9dc226`（已普通 push 至 `origin/feat/T-M3-PRE-07`，远端 head 经 `gh api` 核实一致），经主控 `--no-ff` 合并入 `main`（merge commit `c8aa3ab`；三点 diff 严格 8 个白名单文件：4 A + 4 M，其中 `module.json` 仅 `sources`、`test_gpu_core_module.py` 仅 `data["sources"]` 行、`README.md` 仅末尾追加、`manifest.toml` 仅 `host_tests`/`next_action`/`limits`，`ORIGIN.toml`/vendored `ArmSmmu4K*` 文件/`modules.toml`/`sm8150_gpu_core.c` 零改动）。主控独立复核：worktree 重跑 `tests.test_gpu_iova_bridge` + `test_gpu_core_module` + `test_gpu_smmu4k_import` 13 项全过、`./tools/build drivers`（14 模块 25/25）与 `./tools/check`（909 tests / 72 modules）全过；`nm -u` 白名单（仅 `ArmSmmu4KPagedNeed/Reserve/Cancel/Map/Unmap`）与 `ld -r` 合并后零未定义符号断言通过；官方 8 项源码 mutation 全过，主控另跑 3 项未注册抽查 mutation（部分释放漏检、`used_count` 不递减均被测试捕获）。L3 CI：`kernel.yml` run `52976471448`（https://github.com/m15971505663/raphael-ios18/actions/runs/52976471448 ）与 `host.yml` run `52976471619`（https://github.com/m15971505663/raphael-ios18/actions/runs/52976471619 ）经 `gh run view` 核实 `status=completed`、`conclusion=success`、`headSha=bec9da934e49c806ac28e5cfcf789cd28b9dc226`；debug 对象含 `soc__sm8150__gpu-core/src/sm8150_gpu_iova.o`、`kernel-manifest` OK，`daily profile objects verified: 27 object(s), 13 module(s)`（daily 不含 `gpu-core` 变化）。合并后 `main` 与 `bec9da9` 在 `kernel/ drivers/ boards/ .github/ pins/` `git diff` 为 0 行，按协议 §7 复用该 L3 结论；合并后 `main` 上 `./tools/check` 全绿（939 tests / 74 modules）、`tools/evidence --check` 通过（0 新增 warning）。证据归档 `调试记录/2026-12-31-gpu-iova-paged-bridge/`。
- **未测/遗留**：未接触真机、未做 L5 RAM 冒烟/L6 写入，未实现 SM8150 SMMU MMIO/TLBI/TLBSYNC 硬件时序；桥接不做硬件 TLB 操作也不调用 `ArmSmmu4KPagedRelease`（须调用方 `Unmap`→TLBI/TLBSYNC 后再调 `Release`）；IOVA 窗口/alignment/capacity 均为调用方契约参数而非已证 SM8150 硬件事实；模块仍仅 `debug` profile。测试补强小项（不阻塞）：主控抽查去掉 `bridge_init` 的 `!space->prepared` 单独变异未被测试捕获——零初始化未初始化 space 已被 `input_bits < 32` 断言兜底拒绝，但 `ArmSmmu4KPagedTeardown` 后 `prepared=0` 而 `config.input_bits` 非零的空间缺专门拒绝用例；实现本身 `:280` 已正确检查 `!space->prepared`（头注释承诺绑定 initialized space），后续可顺手补 1 条 `Teardown` 后 `bridge_init` 拒绝断言。未合并远端 main 状态由主控维护，远端 `origin/feat/T-M3-PRE-07` 分支按协议保留。
- **目标**：在 `drivers/soc/sm8150/gpu-core/` 内新增纯 C11、零 libc/零 MMIO 的确定性 IOVA 区间分配器（first-fit + 相邻空闲区合并 + 精确区间释放校验）与对已引入 `ArmSmmu4KPaged` 页表核心的薄桥接层（map 失败回滚 IOVA 与预留页、unmap 成功才释放 IOVA、TLB/TLBSYNC 与物理页释放严格留给调用方），保持 `gpu-core` 仅 `debug` profile，跑 L3 `kernel.yml` 与 `host.yml` 验证新对象编译链接且 `daily` 不变。
- **范围**（严格白名单，见下）：新增 3 个模块文件（`include/sm8150_gpu_iova.h`、`src/sm8150_gpu_iova.c`、`tests/test_gpu_iova.c`）+ 新建 `tests/test_gpu_iova_bridge.py`，仅改 `module.json` 的 `sources` 数组、`README.md` 末尾追加一节、`tests/test_gpu_core_module.py` 的 `data["sources"]` 那一行期望、`kernel/subsystems/gpu/manifest.toml` 的 `host_tests`/`next_action`/`limits`。
- **非目标**：不接 SM8150 SMMU 硬件 MMIO/TLBI/TLBSYNC 时序、不定义未经证实的 SM8150 IOVA 窗口硬件常量、不改 `sm8150_gpu_core.c` 调度器、不进 `daily`/`recovery`、不写 GPU 内存驻留/GPU 页表对象生命周期上层策略、不接触真机。

## 已核实的上游接口与仓库断言（主控已在 `main` 实测核对）

1. **`ArmSmmu4KPaged` 公开 API**（在 `drivers/soc/sm8150/gpu-core/include/ArmSmmu4KPaged.h` 与 `ArmSmmu4K.h` 中，只读，禁止改这两个头）：
   - `ArmSmmu4KStatus` 枚举：`ArmSmmu4KSuccess = 0`、`ArmSmmu4KArgument`、`ArmSmmu4KBadRange`、`ArmSmmu4KOverlap`、`ArmSmmu4KCapacity`、`ArmSmmu4KBudget`、`ArmSmmu4KUnsupported`、`ArmSmmu4KStateMismatch`、`ArmSmmu4KIoError`、`ArmSmmu4KTimeout`、`ArmSmmu4KBusy`、`ArmSmmu4KFault`。
   - 权限位宏枚举：`ArmSmmu4KRead=1`、`ArmSmmu4KWrite=2`、`ArmSmmu4KExecute=4`、`ArmSmmu4KPrivileged=8`；属性结构 `ArmSmmu4KPagedAttrs { unsigned permissions, writeback, shareability; }`。
   - 空间初始化/查询：`ArmSmmu4KPagedInit(ArmSmmu4KPagedSpace *, const ArmSmmu4KPagedConfig *, const ArmSmmu4KPagedPages *)`（`ArmSmmu4KPagedConfig` 含 `input_bits`（32..48）、`output_bits`（32/36/40/42/44/48）、`iova_start`、`iova_end`；`0,0` 表示整个 input range），`ArmSmmu4KPagedNeed(const Space *, iova, bytes, size_t *pages)`，`ArmSmmu4KPagedWorstCase(...)`。
   - 预留-提交：`ArmSmmu4KPagedReservation`（零初始化；FIFO 链表通过表页首 word 链接），`ArmSmmu4KPagedReserve(Space *, size_t pages, Reservation *)`，`ArmSmmu4KPagedCancel(Space *, Reservation *)`。
   - 映射/解映射：`ArmSmmu4KPagedMap(Space *, Reservation *, uint64_t iova, uint64_t bytes, const ArmSmmu4KPagedRuns *, const ArmSmmu4KPagedAttrs *, ArmSmmu4KPagedPlan *)`（写前拒绝返回 Argument/BadRange/Overlap/Capacity；写中 run 畸形会回滚已写叶并返回 BadRange 且 `plan->rolled_back`/`plan->kind` 为 Asid；IoError 表示 space 被 poison）。`ArmSmmu4KPagedUnmap(Space *, iova, bytes, const ArmSmmu4KPagedAttrs *expect, uint64_t *retired, size_t capacity, ArmSmmu4KPagedPlan *)`（叶无效或 `expect` 属性不符时写前返回 `ArmSmmu4KStateMismatch`；`retired` 返回被摘链的空表页物理地址，需调用方完成 TLBI + TLBSYNC 后调用 `ArmSmmu4KPagedRelease(Space *, const uint64_t *retired, size_t count)` 才还给 `pages.release` hook）。
   - 注意 `ArmSmmu4KPaged` 的 `Map`/`Unmap`/`Reserve` 头注释明确写 *"Every function serializes on the caller's lock for the space"*：本桥接层**不加锁**，与 `sm8150_gpu_core` 一样约定由调用方串行调用，并写进头注释。
   - 上游参考测试写法：先读 `drivers/soc/sm8150/gpu-core/tests/test_arm_smmu4k_paged.c`，复用/借鉴其中**假表页分配器 `ArmSmmu4KPagedPages`（固定 4 KiB 对齐页池，记录 `allocate`/`release`/`cpu`/`owns`/`publish` 调用计数与在用量）与假物理 runs `ArmSmmu4KPagedRuns` 的实现方式**，以及测试失败时打印 `FAIL <check_name>` 并返回非零的格式（不要改这个文件本身！）。

2. **模块契约与测试精确断言点（必须同步的行已明确限定）**：
   - `drivers/soc/sm8150/gpu-core/module.json` 当前内容关键字段：
     - `"sources": ["src/sm8150_gpu_core.c", "src/arm_smmu4k/ArmSmmu4KPaged.c"]` → **只允许改为** `["src/sm8150_gpu_core.c", "src/arm_smmu4k/ArmSmmu4KPaged.c", "src/sm8150_gpu_iova.c"]`。
     - `"exports"`、`"tests"`、`"link_check"`、`"include_dirs"`、`"depends"`、`"name"`、`"subsystem"` **一律保持原样不动**（新头 `include/sm8150_gpu_iova.h` 由模块内 `include_dirs=["include"]` 解析；`kernel/module_contract.py` 只要求跨模块 include 才必须进 `exports`，本卡不跨模块导出）。`module.json` 的 `"tests"` 不加新条目（C 测试由新建的 `tests/test_gpu_iova_bridge.py` 直接编译运行，完全沿用 `T-M3-PRE-05` 的成熟模式）。
   - `tests/test_gpu_core_module.py` **只允许改这一行**（当前第 212 行）：
     `self.assertEqual(data["sources"], ["src/sm8150_gpu_core.c", "src/arm_smmu4k/ArmSmmu4KPaged.c"])`
     改为：
     `self.assertEqual(data["sources"], ["src/sm8150_gpu_core.c", "src/arm_smmu4k/ArmSmmu4KPaged.c", "src/sm8150_gpu_iova.c"])`
     其它所有断言（包括 `exports`、`tests`、manifest 的 `limits` 文本必须含 `"MMIO"`、`"debug"`、`"preemption"` 子串）必须原样通过。注意：若你改用多行格式化这行断言导致字符串 diff 多行，也仅限该 `data["sources"]` 断言表达式本身。
   - `kernel/subsystems/gpu/manifest.toml` **只允许改三个键**：`host_tests`（保留现有 4 项不变，追加 `"drivers/soc/sm8150/gpu-core/tests/test_gpu_iova.c"` 与 `"tests/test_gpu_iova_bridge.py"`）、`next_action`（更新文字）、`limits`（可追加新条目或在末尾补充限制，但必须保留原有含义且拼接文本继续含 `"MMIO"`、`"debug"`、`"preemption"`）。`status` 保持 `"porting"`，`modules` 保持 `["soc/sm8150/gpu-core"]`，`boot_args`、`device_smoke`、`evidence` 不动。
   - `drivers/soc/sm8150/gpu-core/README.md`：保留全部既有内容，仅在文件末尾追加一节说明 `sm8150_gpu_iova` 的职责、契约参数属性（非硬件常量）、map/unmap 失败与 TLB 同步顺序、测试与 mutation 覆盖。不要动 `ORIGIN.toml`（新 C/H 是本仓自研代码，不是 vendored 文件；`test_gpu_smmu4k_import.py` 会严格核对 `ORIGIN.toml` 与 vendored 文件哈希！）。

## 设计契约（必须实现的行为；命名用 `sm8150_gpu_iova_*` / `struct sm8150_gpu_iova_*`，风格对齐 `sm8150_gpu_core.h`）

### 1. IOVA 区间分配器（纯逻辑，caller-supplied storage）
- 上下文结构 `struct sm8150_gpu_iova_alloc`（调用方提供存储并清零后 init），内部管理一段 `[window_start, window_end)` 的字节区间与调用方预分配的空闲区数组 `struct sm8150_gpu_iova_region { uint64_t start, bytes; }`（`regions` 指针 + `capacity` + 当前空闲区数量，或等价固定容量表示，但**禁止任何动态内存分配**）。空闲区按地址升序维护。
- `init` 参数校验（失败返回明确错误码且不留下半初始化可用状态）：`window_start`/`window_end` 必须非重叠倒置（`window_end > window_start`）、二者均 4096 对齐；`align` 非零、是 2 的幂且为 4096 倍数；`regions != NULL`、`capacity >= 1`（`capacity==0` 时连初始整个空闲区都放不下，必须拒绝或明确返回容量错——建议 `capacity >= 1` 并在卡内测试覆盖）。成功后初始状态为单个空闲区 `[window_start, window_end - window_start)`。
- `alloc(out_iova, bytes)`：`bytes` 必须非零且 4096 对齐（否则参数错）；按**地址升序 first-fit** 找第一个能容纳对齐后 `[align_up(cur, align), align_up(cur, align) + bytes)` 且末端 `<= window_end` 的空闲区；分配后把该空闲区拆成前后两段（前段剩余为空则移除/前移数组元素，后段剩余为空同理），若需要插入剩余段而空闲区数组容量已满则**拒绝分配（Capacity 错）并保持原状态完全不变**。所有 `cur + bytes` 等加法必须先做 `> UINT64_MAX - x` 溢出检查，禁止回绕。
- `free(iova, bytes)`：拒绝未对齐、`bytes==0`、越出窗口、溢出、或与任何当前已分配区间不完全相等的请求（精确匹配释放：不支持部分释放，未知区间/重复释放返回错误码且状态不变）。释放成功后插回空闲区并**立即合并相邻（`prev.start + prev.bytes == cur.start`）及首尾相接（`cur.start + cur.bytes == next.start`）的空闲区**，保证释放后空闲区数量只减不增、数组永不因碎片堆积虚满（即：只要总空闲区间数量逻辑上未超容量，合并后不占多余槽位——注意单区分配拆两段最多 +1，只有同时两侧都无邻接空闲且空闲区数已达 capacity 时 alloc 才可报 Capacity；而 `free` 把一个已分配洞合回空闲链时净增空闲区数 ≤ 0，绝不会因 capacity 失败）。
- 提供只读统计/查询接口（如已分配字节数、空闲字节数、空闲区段数、`owns_range(iova, bytes)` 或查找某区间是否处于已分配状态），供桥接层与测试断言不变量使用。

### 2. 与 `ArmSmmu4KPaged` 的薄桥接层（纯 C，零 MMIO/零 TLB 操作）
- 桥接上下文持有 `ArmSmmu4KPagedSpace *space`（调用方已 `ArmSmmu4KPagedInit` 初始化）与 `struct sm8150_gpu_iova_alloc *alloc`，约定桥接分配器窗口必须包含在 `space->config` 允许映射范围内（init 时校验并在测试覆盖窗口超出 `space` 范围被拒绝或映射拒绝透传的路径）。
- **Map**（函数签名自定并在 README 写明）：输入 `bytes`、`attrs`、`ArmSmmu4KPagedRuns`（物理 runs 由调用方回调提供）、调用方提供的 `ArmSmmu4KPagedReservation` 存储指针；步骤严格为：
  1. 参数校验（`bytes` 非零 4096 对齐、`space`/`runs`/`reservation` 非空等）；
  2. 在 `alloc` 中按 first-fit 分配 IOVA（失败直接返回错误，不碰页表）；
  3. `ArmSmmu4KPagedNeed`（只读查询是否需要/重叠/越界——若返回非 `ArmSmmu4KSuccess` 立即释放第 2 步 IOVA 并返回）；
  4. `ArmSmmu4KPagedReserve`（把需要的表页取到 reservation；若失败调用 `ArmSmmu4KPagedCancel` 归还本次已预留页、释放 IOVA 并返回）；
  5. `ArmSmmu4KPagedMap`（传入 `reservation`）；若返回非 `ArmSmmu4KSuccess`：**必须释放 IOVA 回 `alloc`**，并**调用 `ArmSmmu4KPagedCancel` 归还 reservation 中残留的未用表页**（注意：`Map` 消耗掉的表页若已用于回滚写入应保持树自洽；取消剩余预留只归还 reservation 里还挂着的页——以 `ArmSmmu4KPaged.h` 语义为准并在头注释/README 写明）；
  6. 成功时输出分配到的 `iova` 与 `ArmSmmu4KPagedPlan`（TLB plan 通常是 None，由 `Map` 给出），并说明 reservation 内若有剩余页由调用方 `Cancel` 或用于下次 map（建议桥接在 Map 成功后也对 reservation 剩余页做 `Cancel` 或要求调用方传临时零初始化 reservation 并在桥内 `Cancel` 收尾——选定一种清晰语义并测试验证无表页泄漏）。
- **Unmap**：输入 `iova`、`bytes`、`expect`（可为 NULL 或指定属性）、调用方提供的 `retired` 数组与 `capacity`、输出 `ArmSmmu4KPagedPlan`；调用 `ArmSmmu4KPagedUnmap`；**只有返回 `ArmSmmu4KSuccess` 时才调用 `alloc` 的精确释放把 `[iova, bytes)` 还给 IOVA 分配器**；任何失败（含 `StateMismatch`）都不得释放 IOVA。桥接层**绝不调用 `ArmSmmu4KPagedRelease`**（那必须在调用方完成硬件 TLB 失效 + TLBSYNC 之后才能做——本卡不做硬件 TLB 操作；测试里在模拟 TLBSYNC 后直接调用上游 `ArmSmmu4KPagedRelease` 验证 `pages.release` 收回页数与计数自洽）。README 与头注释必须明确写出真实硬件接入顺序：`Unmap` → 调用方 TLBI（按 `plan.kind`）+ TLBSYNC → `ArmSmmu4KPagedRelease`。

## 范围（严格白名单——只允许下列文件变更）

允许新建（`A`）4 个：
1. `drivers/soc/sm8150/gpu-core/include/sm8150_gpu_iova.h`（`SPDX-License-Identifier: BSD-2-Clause-Patent`，只 include `<stdbool.h>`/`<stddef.h>`/`<stdint.h>` 与 `"ArmSmmu4KPaged.h"`）
2. `drivers/soc/sm8150/gpu-core/src/sm8150_gpu_iova.c`（`SPDX-License-Identifier: BSD-2-Clause-Patent`，零 libc/零 malloc/free/memcpy/memset/printf/stdio/stdlib/string.h/锁/MMIO；`nm -u` 引用仅限 `ArmSmmu4KPaged*` 白名单符号）
3. `drivers/soc/sm8150/gpu-core/tests/test_gpu_iova.c`（host 测试 C 文件，可用 `<stdio.h>` 打印 `FAIL <name>` 与汇总）
4. `tests/test_gpu_iova_bridge.py`（Python 标准库 unittest，首行 docstring 说明本测试抓到的缺陷类别，顶部 docstring 或注释不含 `/home/` 绝对路径）

允许修改（`M`）4 个（且只能按上述指定部分改）：
5. `drivers/soc/sm8150/gpu-core/module.json`（仅 `sources` 数组）
6. `tests/test_gpu_core_module.py`（仅 `data["sources"]` 期望那一行）
7. `drivers/soc/sm8150/gpu-core/README.md`（仅末尾追加一节）
8. `kernel/subsystems/gpu/manifest.toml`（仅 `host_tests`/`next_action`/`limits` 三键）

**严禁修改**（发现非改不可则停下报告主控裁决）：`ORIGIN.toml`、`ARM_SMMU4K_LICENSE.txt`、`include/ArmSmmu4K.h`、`include/ArmSmmu4KPaged.h`、`src/arm_smmu4k/ArmSmmu4KPaged.c`、`src/sm8150_gpu_core.c`、`include/sm8150_gpu_core.h`、`include/sm8150_gpu_abi.h`、`tests/test_arm_smmu4k_paged.c`、`tests/test_gpu_core.c`、`tests/test_gpu_smmu4k_import.py`、`tests/test_module_contract.py`、`tests/test_tasks_board.py`、`boards/raphael/modules.toml`、任何 `board.toml`、任何任务卡状态行/`docs/TASKS.md`/`docs/STATUS.md`/`docs/SUBSYSTEMS.md`。除上述 8 个白名单文件外 `git diff --name-only main...HEAD` 不得出现任何其它文件。

## 测试与验证要求

1. **C host 测试 `test_gpu_iova.c`** 至少覆盖以下命名断言（每个断言失败时打印 `FAIL <断言名>` 并非零退出；断言名可自定但需在报告与 mutation 中一一对应）：
   - init 参数拒绝：倒置窗口、非 4K 对齐窗口/align、align 非 2 幂、`capacity=0`、NULL regions；
   - 基本 alloc/free：连续多次分配地址升序不重叠、first-fit 选最低可用洞（先分配 A、B、C，释放 B 后下一次小分配落在 B 原地址）、相邻合并（释放相邻块后合并成一块、再分配大块成功）、首尾环绕释放合并、重复释放/部分释放/越界释放拒绝且状态不变；
   - 精确 Capacity：把 `capacity` 设为较小值（如 2 或 3），构造需要拆分出 3 段以上空闲区的分配序列，断言第 3 段拆分请求返回 Capacity 且**已分配区间与已有空闲区完全未被破坏**（不是部分修改后再报错）；
   - 算术溢出与窗口边界：`bytes` 使 `align_up` 或 `iova + bytes` 接近/超过 `UINT64_MAX`、请求恰好填满窗口末端（允许）与多 4096 B（拒绝）边界；
   - 桥接正向集成：用假表页分配器（至少 64 个 4 KiB 对齐静态/数组成员页，非 `malloc`）`ArmSmmu4KPagedInit` 初始化真实 `ArmSmmu4KPagedSpace`（`input_bits=32, output_bits=32` 或 `iova_start/iova_end` 限定在测试窗口），`sm8150_gpu_iova_map` 映射一段 runs → `ArmSmmu4KPagedLookup` 验证叶描述符物理地址正确 → `sm8150_gpu_iova_unmap` 成功 → IOVA 回到 `alloc` 可再次分配 → 模拟 TLBSYNC 后 `ArmSmmu4KPagedRelease` 使假分配器 `release` 调用次数与 `allocate` 在用量归零（或符合保留空表语义，用 `Teardown` 收尾后断言假表页池在用量为 0）；
   - 桥接 map 失败回滚（至少 3 个独立场景）：
     a) `ArmSmmu4KPagedNeed` 阶段拒绝（例如 IOVA 区间超出 `space->config.iova_start..iova_end` 限定窗口导致 `BadRange`/`Overlap`）→ IOVA 未泄漏、空闲区不变；
     b) `Reserve` 阶段表页池耗尽返回 `Capacity` → 已取的表页被 `Cancel` 归还（假分配器无页泄漏）、IOVA 未泄漏；
     c) `Map` 阶段因 `ArmSmmu4KPagedRuns.run` 回调返回畸形物理 run（未对齐或长度为 0）触发写后回滚或写前拒绝 → 函数返回非 `ArmSmmu4KSuccess`，断言 IOVA 被归还 `alloc`（后续同地址 alloc 仍成功）且 `ArmSmmu4KPagedAudit`（或 `Lookup`）验证目标区间无残留有效叶/状态自洽；
   - 桥接 unmap 属性不匹配（`expect` 传错误属性）→ `ArmSmmu4KPagedUnmap` 返回 `ArmSmmu4KStateMismatch` 且桥接**不释放 IOVA**（IOVA 仍归该映射所有，用正确 `expect` 重试 unmap 成功）；已映射 IOVA 若超出 IOVA 分配器范围之类路径也测到不释放。
2. **Python 包装测试 `tests/test_gpu_iova_bridge.py`**（参考 `tests/test_gpu_smmu4k_import.py` 的结构）：
   - 用 `gcc`（及 `clang` 若 `shutil.which` 存在）以 `-std=c11 -O2 -fno-builtin -fno-stack-protector -Wall -Wextra -Werror` 在 `tempfile.TemporaryDirectory` 内编译 `test_gpu_iova.c` + `src/sm8150_gpu_iova.c` + `src/arm_smmu4k/ArmSmmu4KPaged.c`（include `-Iinclude`），断言编译 rc=0、运行 rc=0 且输出含成功汇总行；
   - 符号门禁：用相同 flags 单独编译 `src/sm8150_gpu_iova.c` 为 `.o`，`nm -u` 列出的未定义符号**全部属于白名单**（仅限桥接实际调用的 `ArmSmmu4KPaged*` 公开 API 符号，或为空；不得出现 `malloc`/`calloc`/`free`/`memcpy`/`memset`/`printf`/`abort` 等任何其它符号）；再执行 `ld -r sm8150_gpu_iova.o ArmSmmu4KPaged.o -o combined.o` 断言合并对象 `nm -u` 输出为空（零未定义符号）；
   - **源码 mutation ≥ 6 项**（放在 `tempfile.TemporaryDirectory` 复制 `sm8150_gpu_iova.c` 后做精确唯一锚点替换，每个先 `assert source.count(old) == 1`，变异后 **C 编译必须 rc=0**，再编译链接测试 C 运行断言 **rc != 0 且输出含指定 `FAIL <断言名>`**；测试运行的是非 mutation 的 C 测试二进制，不存在递归调用问题）。建议覆盖（实现完成后按真实代码选 ≥6 个有效唯一锚点）：(1) 去掉 alignment 对齐向上取整（或 align 掩码错用）；(2) 窗口末端判断用 `>=` 拒绝恰好填满窗口或漏检越界；(3) 释放时不合并相邻空闲区；(4) `alloc` Capacity 失败前已部分写入空闲区数组（破坏回滚）；(5) 桥接 Map 失败漏调释放 IOVA（IOVA 泄漏）；(6) 桥接 Map 失败漏调 `ArmSmmu4KPagedCancel`（预留页泄漏）；(7) 桥接 Unmap 未检查返回码失败也释放 IOVA；(8) `iova + bytes` 溢出检查删除。每项在报告中列出 mutation 名 → 命中的 `FAIL` 断言名与 rc。
   - Python 测试必须自包含（不访问外网、不读仓库外固定绝对路径、不碰共享 `inputs/`），运行总时长控制在 60 秒以内。
3. **本地门禁**：新文件先 `git add`，然后在 worktree 内依次跑：
   - `python3 -m unittest -v tests.test_gpu_iova_bridge tests.test_gpu_core_module tests.test_gpu_smmu4k_import`
   - `./tools/build drivers`
   - `python3 tools/tasks validate --check-board`（注意：本卡禁止改 `docs/TASKS.md`，若因主仓其它并发建卡导致 `--check-board` 报 `TASKS.md` 同步差异，记录主仓 `main` 状态并在 worktree 内以 `python3 tools/tasks validate` 与 `git diff` 白名单核对为准——但当前基线 `TASKS.md` 应已同步，先实测）
   - `python3 tools/evidence --check`
   - `./tools/check`（必须全绿；新文件先 `git add`）
   - `python3 tools/evidence --check --evidence-dir <工作区调试记录目录>`（在主仓路径执行只读校验亦可，命令里不写进 git 跟踪文本 `/home/`）
4. **L3 CI（必须过才可报完成）**：
   - **授权普通 push `feat/T-M3-PRE-07` 到 origin**（严禁 `--force`、严禁 push `main`、严禁 tag/Release）。
   - push 后按精确 `headSha == 本次 HEAD sha` 在 `m15971505663/raphael-ios18` 找到 `kernel.yml` 与 `host.yml` 的 run（按 `gh run list --branch feat/T-M3-PRE-07 --json databaseId,workflowName,headSha,status,conclusion,url` 过滤，处理 GitHub 索引延迟：有界循环最多 15 次、每次间隔 6 秒查找，找不到再报错）。
   - 等待 CI 用分段有界命令 `timeout 540 gh run watch <id> -R m15971505663/raphael-ios18 --exit-status --interval 30`（外层返回码 124 只是本地 watch 超时，**远端 CI 仍在跑，绝不可因此重推或空提交**——重推会触发 cancel-in-progress 取消快好的 CI；用 `gh run view` 看 `status`/`conclusion` 续等直到 `completed`）。
   - `kernel.yml` 与 `host.yml` 必须 `status=completed` 且 `conclusion=success`、`headSha` 精确匹配。核对 `kernel.yml` 日志（`gh run view <id> --log` 或对应 step 摘录）：debug 对象列表包含 `soc__sm8150__gpu-core/src/sm8150_gpu_iova.o`、`kernel-manifest` 校验 OK，daily 非链接检查通过（报告抄录实际打印的 daily/debug object 数行）。

## 提交、证据与报告

- **证据目录**：写到工作区仓库外目录 `调试记录/2026-12-31-gpu-iova-paged-bridge/`（绝对路径 `/home/zengfan/文档/默认项目/k20pro/调试记录/2026-12-31-gpu-iova-paged-bridge`，内含 `README.md`、`结论.md`、脱敏 `commands.txt`（绝对路径替换为 `<repo>`/`<wt>`）、`logs/`（unittest、drivers、nm/ld -r、mutation 详情、tools/check、kernel/host CI 关键摘录）；若写 `evidence.json`：`date` 必须为 `"2026-12-31"`、`topic` 必须为 `"gpu-iova-paged-bridge"`，不含 `/home/` 或 `/Users/` 路径，并在主仓跑 `python3 tools/evidence --check --evidence-dir /home/zengfan/文档/默认项目/k20pro/调试记录` 确认通过且新增 warning 为 0）。
- **提交**：在 worktree `feat/T-M3-PRE-07` 分支本地 commit（必要时拆 1～2 个清晰提交，但最终一次普通 push 到 `origin/feat/T-M3-PRE-07`），提交说明 `gpu: add debug-only IOVA allocator and paged bridge`（≤80 字符），正文写动机、参考（`ArmSmmu4KPaged.h` API 语义与 `T-M3-PRE-05` 来源）、验证命令与真实结果、未测项。提交后确认 `git status --porcelain` 干净。
- **未测项必须如实写**：未接触真机、未调用 `tools/device`/fastboot/adb、无 L5 RAM 冒烟、未做 SM8150 SMMU MMIO/TLBI/TLBSYNC 硬件时序验证、IOVA 窗口与 alignment 均为契约参数非已证硬件常量、未进 `daily`/`recovery`、未合并 `main`、未改任务卡状态。

## 工作目录与返回格式（WorkBuddy 子代理适配）

- 只在你的专属 worktree `/home/zengfan/文档/默认项目/k20pro/worktrees/T-M3-PRE-07`（分支 `feat/T-M3-PRE-07`）工作。**注意 WorkBuddy 的 Bash 工具没有 `workdir` 参数**：每条 shell 命令都必须以 `cd /home/zengfan/文档/默认项目/k20pro/worktrees/T-M3-PRE-07 && ` 开头（或用 `git -C <worktree>` / 绝对路径），先确认 `pwd` 正确再改文件；所有 read/edit/write 工具一律传该 worktree 下的绝对路径。严禁在主仓 checkout 或其它并行 worktree（`T-M2-PRE-01`、`T-M1-PRE-03`）里写任何文件。仓库共享 `inputs/` 与 `research/xnu` 只读。
- 禁止调用 `tools/device`、fastboot、adb，禁止绑定 UDP 5140，不接触手机。
- 完成后最终回复只输出以下固定结构（中文）：
  - 任务：`T-M3-PRE-07`
  - 结果：完成 / 阻塞 / 失败
  - 提交：commit sha 列表、分支名、push 后的远端分支 head sha
  - 验证：各命令真实结果（C checks 数、nm/ld -r 结果、mutation 逐项名称/compile rc/run rc/命中 FAIL、tools/check 测试数、drivers 结果、kernel.yml/host.yml 的 run ID、URL、headSha、conclusion 与 debug/daily 对象数摘录）
  - 证据/产物：文件清单与证据目录路径
  - 未测/遗留：open items 与边界说明
