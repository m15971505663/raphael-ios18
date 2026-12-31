# T-M3-PRE-03 — B1 GPU 内核核心第一批：gpu 子系统 manifest 与单环调度/时间线核心模块

- **状态**：done
- **依赖**：T-FW-06（外部模块 CI 与 `kernel/manifest.py` 按单一 profile 构建/校验已落地，使候选模块只进 `debug` 而不污染 `daily`；ADR-0004 B1 与 `pins/gpu-userland.toml [turnipmetal]` 已由主控落 `main`）
- **证据**：实现提交 `f788f37f913ad26abf3b229afb016a640e6223c5`（已普通 push `origin/feat/T-M3-PRE-03`），经主控 `--no-ff` 合并入 `main`；L3 macOS `kernel.yml` run `52941899752`（URL `https://github.com/m15971505663/raphael-ios18/actions/runs/52941899752`）与 `host.yml` run `52941899763` 均在 `f788f37` 上 **completed / success**（GitHub API 已核）：debug 链接 14 模块含 `soc/sm8150/gpu-core`，daily 非链接检查 13 模块/27 对象不含它；合并后 `main` 在 `kernel/ drivers/ boards/ .github/ pins/ tools/` 下与 `f788f37` 零差异。主控独立复验：`nm -u` 证实模块 `.o` 0 个未定义外部符号；gcc/clang `-O2 -fno-builtin` 与 clang ASan+UBSan 下 141 项 C 检查全过；`tests/test_gpu_core_module.py` 9 个源码 mutation 均编译 rc=0、运行非零并命中命名断言；合并后干净 `main` 上 `./tools/check`（853 tests across 68 modules）、`./tools/build drivers`（14 modules, 25/25 tests）、`python3 tools/evidence --check`（8 subsystems, 31 evidence）均通过。证据归档 `调试记录/2026-12-31-b1-gpu-core-single-ring/`。
- **未测/遗留**：纯主机可移植核心，未接触真机、无 L5/L6，不宣称 M3 Gate 或 GPU 硬件可用；未实现 GMU/HFI/zap/CP/SMMU MMIO、固件加载与内存/驻留/地址空间/页表核心；容量/`hang_ticks` 等均为契约值非硬件事实。范围记录：分支相对原白名单额外修改了 `tests/test_kernel_manifest.py` 1 行（把 `soc/sm8150/gpu-core` 加入精确模块路径期望列表），属 `debug` 加模块引起并集变化的必要同步（未放宽断言），主控审核认可并合入。后续 GPU 内存/页表核心拆小卡接入本模块接口；`origin/feat/T-M3-PRE-03` 远端分支保留在 `f788f37` 未删。
- **目标**：按 ADR-0004 B1 建立首个 GPU 内核外部模块 `drivers/soc/sm8150/gpu-core/`（纯 C11 可移植核心，实现版本化 GPU ABI、时间线事件与**单硬件环 + job 边界优先级**调度核心），建立 `kernel/subsystems/gpu/manifest.toml`（子系统 manifest 数 7→8 的精确同步），并**只把该模块加入 `boards/raphael/modules.toml` 的 `debug` profile**（绝不加入 `daily`/`recovery`），用 `T-FW-06` 的 profile 隔离在 macOS `kernel.yml` CI 上验证 debug 链接通过且 daily 对象集合不含它。
- **派发与验收记录**：前置 `T-FW-06` 验收合入 `main` 后，本卡于 2026-12-31 由主控标 `doing` 并派发执行，现已验收合并标 `done`；全程为主机侧实现与 CI，不接触真机、不声明任何 M3 Gate 通过。

## 背景与设计约束（已核对 `main` 现状，执行时按合并后的 `T-FW-06` 复核）

- ADR-0004 B1（`docs/adr/0004-gpu-turnipmetal-style.md`）：真机证实 a640 `ADRENO_PREEMPTION` 可用前（由 `T-M3-PRE-04` 取证），调度一律为单硬件环 + job 边界优先级；契约基线见已入库模型 `tests/gpu_pre/`（`docs/gpu-pre-research.md` §6）。
- `kernel/module_contract.py`：
  - `module.json` `sources` 支持 `.c`/`.cpp`，`subsystem` 必须存在 `kernel/subsystems/<name>/manifest.toml`；每个 `module.json` 的 `depends` 必须**在每个启用它的 `modules.toml` profile 列表内**（`validate_modules` 逐 profile 查闭包，`enabled_module_specs` 也查闭包）。
  - `ci_modules.py` 用 macOS clang `-arch arm64e -mkernel -fno-ptrauth-*` 编译模块源码并链接进 XNU `kernel.macho`（XNU 环境无 libc++/libSystem 默认保证）：**本卡用纯 C11 `.c` 源码**（与现有 `drivers/protocol/power-policy`、`drivers/protocol/touch-core` 一致），不引入 C++ STL/`new`/异常/RTTI，避免 `_Znwm`/`__cxa_*`/异常表等运行时符号导致 XNU 链接失败；模块核心用**固定容量存储池（由调用方/初始化配置给定数组容量与内存）或显式注入分配/释放回调**，不得在 portable 核心直接调用 `malloc`/`free` 后又假设 XNU 链接环境（若用注入回调，host tests 注入测试分配器，kernel CI link_check 路径只编译不调用外部未定义符号——`link_check` 只查符号存在于 `.o` 但链接进 XNU 时整个 `.o` 的外部未定义符号都必须被 XNU/其它已链接模块满足！所以 portable 核心内部尽量零外部符号依赖，只依赖自身静态函数与标准整数运算，最稳妥）。
  - `module.json` 字段须满足 `kernel/module_contract.py` 全部校验（参考现有 `drivers/protocol/power-policy/module.json`、`drivers/protocol/touch-core/module.json` 的字段结构：`schema_version/name/subsystem/description/sources/include_dirs/depends/exports/tests/link_check` 等——先读现成模块 `module.json` 与 `kernel/module_contract.py` 的 required keys 再写，不臆造字段）。
- `tests/test_module_contract.py:114` 当前断言无参 `enabled_module_specs(ROOT)`（并集）返回精确的 **13** 个模块有序列表。本卡把新模块加入 `debug` 后，并集会多出新模块（14 个）——**必须同步把新模块路径按依赖优先顺序加进该测试的期望列表**（这是精确预期更新，不是放宽；不得改其它模块顺序或删断言）。同时核对其它可能钉住模块总数（如 `13 module(s)` 或列表长度）的测试，逐个用精确期望值更新并在报告中列出改动行；**严禁**把精确断言改成 `>=` 或删除。
- `kernel/subsystems/` 现有 7 个 manifest（`core-kernel, cpu, display, platform, storage, touch, usb`）；`tests/test_tasks_board.py` 约 364 行有 `self.assertEqual(len(manifests), 7)`，且检查 `docs/SUBSYSTEMS.md` 标记块与 manifest 一致、每个 manifest 在 `docs/subsystems/<name>.md` 有对应页（`docs/subsystems/gpu.md` **已存在**，无需新建）。`tools/check` 的 `REQUIRED_SUBSYSTEMS` 只要求那 5 个必备 manifest 存在，允许新增第 8 个 `gpu`。
- `manifest.toml` schema（`tools/check` 中 `MANIFEST_REQUIRED_KEYS` / `MANIFEST_TEST_KEYS` / `MANIFEST_ALLOWED_KEYS`）严格限定允许键；参考 `kernel/subsystems/display/manifest.toml`（`depends = ["platform"]`）写，`depends` 只能依赖已存在的子系统 manifest 且不得造成环，`boot_args = []`（本卡不新增任何 boot-arg！），`device_smoke = []`，`status = "porting"`，`evidence` 按 schema 类型给 `[]`（若 schema 要求非空才按其规则），`next_action` 写明后续内存/空间核心引入与 `T-M3-PRE-04` 真机 revision 取证，`limits` 明确写无 GMU/HFI/zap/CP MMIO、无 SMMU 硬件寄存器写入、未真机验证、仅 `debug` profile。

## 范围（允许修改/新建的文件白名单）

- 新建 `drivers/soc/sm8150/gpu-core/` 下文件（模块目录内）：
  - `module.json`、`README.md`（职责、边界、ABI 版本、来源/设计依据、host test 与 CI 方法、限制）；
  - 公开头（如 `include/sm8150_gpu_core.h` 或 `include/sm8150_gpu_abi.h` + `include/sm8150_gpu_core.h`，按 `module.json` `include_dirs`/`exports` 规则声明；若参考/引入 TurnipMetal `gpu_abi.h` 的 ABI 编号思想或片段须标注 `BSD-2-Clause-Patent` 与 `Origin:`，自研纯 C 部分用 `SPDX-License-Identifier: BSD-2-Clause-Patent`；**不要直接整文件照搬上游 `gpu_abi.h` 的 16KiB/时钟常数当 raphael 事实**）；
  - 纯 C11 源（`src/...c`）实现下述核心契约；
  - 模块内主机测试 C 程序（如 `tests/test_gpu_core.c`）接入 `module.json` `tests`（核对现有模块 `tests` 字段格式与 `./tools/build drivers` 如何编译运行模块测试）和 `kernel/subsystems/gpu/manifest.toml` `host_tests`。
- 新建 `kernel/subsystems/gpu/manifest.toml`。
- 修改 `docs/SUBSYSTEMS.md`（**只能**通过运行 `python3 tools/evidence --write-subsystems-md` 重新生成标记块，不得手改标记块内文字；标记块外内容保持原样）。
- 修改 `tests/test_tasks_board.py`：**只允许把 `self.assertEqual(len(manifests), 7)` 中的 `7` 改为 `8` 这一处数字**（若该文件其它行因主控并发更新任务卡状态与你冲突，不要改任何任务卡/状态断言，其余行保持原样，冲突留主控合并处理）。
- 修改 `tests/test_module_contract.py`：**只允许在 `test_repository_modules_valid_and_enabled` 的期望模块路径列表中按依赖顺序加入 `soc/sm8150/gpu-core` 及同步该测试内直接相关的精确计数期望**；不得改其它断言或放宽为子集/不等式。
- 修改 `boards/raphael/modules.toml`：**只允许在 `[profiles].debug` 数组中增加 `"soc/sm8150/gpu-core"`**（及若本模块 `module.json` 声明了当前不在 `debug` 列表的新增模块 `depends`，但该情况下优先选 `depends` 为已在 `debug` 内模块或 `depends = []` 避免跨 profile 改动）；**`daily` 和 `recovery` 数组必须保持与基线逐字节一致**，文件其它行不动。
- 新建 `tests/test_gpu_core_module.py`（允许新建的模块主机测试 Python 入口，用于运行/核验模块 C host tests 与模块源码 mutation 测试，会被 `./tools/check` 的 `tests/test_*.py` 自动发现；除它以外不得在 `tests/` 新建其它文件）。
- 不修改 `tests/gpu_pre/`（保留 `T-M3-PRE-01` 预研基线原样，正式模块代码放在 `drivers/soc/sm8150/gpu-core/` 自包含实现，不跨目录 include `tests/`）。
- `module.json` 具体格式提示（已核对 `drivers/protocol/power-policy/module.json` 与 `module_contract.py`）：`name` 须匹配 `^[a-z][a-z0-9_]*$`（如 `"sm8150_gpu_core"`）；`tests` 是对象列表 `[{"name": "...", "sources": ["tests/xxx.c", "src/xxx.c"]}]`；`link_check.symbol` 填源码中真实定义的**非 static 全局函数符号名**，`link_check.marker` 填源码里以 `const char <数组名>[] = "...";` 形式真实定义的字符串字面量（`ci_modules.py` 与 `kernel/manifest.py` 会在编译产出的 `.o` 字节里检查 symbol 和 marker 存在）；模块源码若 include `<stdint.h>`/`<stddef.h>` 等 freestanding 头安全，不要依赖 XNU 内核专有头导致 Linux host gcc 编不过（保持 portable 纯 C11，无 MMIO/锁/分配器外部依赖）。

## 模块核心最小契约（纯 C11，确定性、无硬件寄存器访问）

1. **版本化配置与句柄**：初始化配置含 ABI 版本 + 结构大小 + 容量上限（jobs/programs/queues/events），版本/大小/越界拒绝且不改变状态；句柄携带 slot + generation，关闭/销毁/释放后旧句柄一律拒绝；重复关闭/释放/初始化拒绝且不破坏状态。
2. **单环与时间线**：一次最多 1 个 `in_flight` job，job 不可分割不可中途抢占；`step` 按 `work_units` 推进，`interrupt`/fence 退休只在最后工作单元完成后允许（未完成的 job 退休请求拒绝）；事件值单调不回退；队列 `submitted/reached/fault` 与信号投递只在退休时生效。
3. **依赖门禁（双门禁都要测到 mutation）**：job ready 必须同时满足 (a) 队列前驱 `reached >= job_seq - 1`（同队列无事件 wait 的后序 job 也不得越过受阻前序 job）；(b) 所有事件 wait `event_value >= wait_value`。删除任一条件的源码 mutation 都必须被对应测试击杀。
4. **job 边界选择顺序**：先 ready 的 `render_server`（Desktop）程序 job；再非 render-server 中累计已服务 `work_units`（确定性计数，不读墙钟）最少的程序；再同程序内 `served_seq` 轮次最旧的队列（测试须让 `arrival` 与 `served_seq` 相反以独立验证轮次）；再按到达顺序。删除 Desktop 优先、删除公平比较、删除队列 `served_seq` 轮次的 mutation 均必须被击杀。
5. **挂死检测与恢复**：注入 `progress` 回调（C 函数指针 + `void *ctx`），`tick` 连续无进展达到配置阈值只产生一次 `ring_failed` 事件/计数（同次停顿后续 `tick` 不重复报；有进展复位）；`recover(blame)` 对归责 job、`stood`（经历过一次未归责恢复）的 job、所属程序已关闭的 job 执行跳过（记 `fault_value`、推进 `reached`、投递 signal），其余在飞 job 重置进度重放（`stood=true`），绝不重启已关闭程序 job。跳过逻辑与 `stood` 规则的 mutation 均须被击杀。
6. **生命周期**：job 对 program 与引用到的 event 持引用计数；程序关闭/事件释放后句柄立即失效，但在飞 job 引用对象内存保持有效直至 job 退休；所有 job 退休、队列销毁、程序关闭、事件释放后活跃对象计数归零（无泄漏）。队列尚有 job 时销毁队列拒绝（`Busy`）。

## 非目标 / 红线

- **不接触真机**：不调用 `tools/device`、不跑 `fastboot`/`adb`；不实现 GMU/HFI/zap/CP/SMMU MMIO 或固件加载；不 import 旧仓或旧迁移仓代码。
- 不改 `daily` 或 `recovery` 的 `modules.toml` 列表，不进 `boards/raphael/board.toml`，不新增 boot-arg、不新增 ADR 文件、不改 `pins/`（pin 已由主控落好）、不改 `tools/`、`tools/build`、`kernel/ci_modules.py`、`kernel/manifest.py`、`kernel/module_contract.py`（如发现工具 bug，停止并报告主控，由主控另立工程卡）。
- 不在本卡 vendor TurnipMetal `GpuMemory`/`GpuResidency`/`GpuSpace`/`ArmSmmu4K` 大段源码（内存/页表核心引入留待本卡冻结模块接口后由主控拆后续小卡）；本卡可只参考 `gpu_abi.h` 的版本握手思想（若逐字复制片段必须遵守 BSD-2-Clause-Patent `Origin`/SPDX）。
- 不改任何任务卡状态、`docs/TASKS.md`、`docs/STATUS.md`；`tests/test_tasks_board.py` 除 `7`→`8` 外一律不动。
- 提交文本不得含 `/home/`、旧废弃仓名、私钥/口令、设备标识；新文件先 `git add` 再跑 `./tools/check`。

## 验收

- [x] 范围合规：`git diff --name-only main...HEAD` 含白名单路径及主控验收核准的 `tests/test_kernel_manifest.py` 1 行精确列表同步（详见上方 `未测/遗留`）；`boards/raphael/modules.toml` 的 `daily` 与 `recovery` 列表与基线完全一致；`docs/SUBSYSTEMS.md` 只有生成标记块内新增 `gpu` 行；`tests/test_tasks_board.py` 只有 `len(manifests)` 的 `7→8` 一行改动。
- [x] 模块 C host tests 覆盖上述全部 6 条契约（含同队列前序受阻时后序 job 不得上环、`arrival` 与 `served_seq` 相反的轮次用例），并在 `tests/` 新增（或模块测试经 `./tools/build drivers` 自动运行）Python/C **源码 mutation 测试**：至少覆盖「去队列前驱 `reached` 门禁」「去事件 wait 门禁」「去 Desktop 优先」「去 `served_seq` 轮次」「去挂死阈值单次通知」「去关闭程序跳过」6 种 mutation，每种断言变异源码编译成功且测试进程非零退出；若新建 `tests/test_gpu_core_module.py`（允许作为本卡模块主机测试入口新建该测试文件，属本卡测试范围）须确保 `./tools/check` 自动发现并全绿。
- [x] `./tools/build drivers` 全过（模块数随新增 1 个真实增加，报告记录输出），`python3 tools/evidence --check` 与 `python3 tools/evidence --check-subsystems` 通过（注意后者在本仓 `--help` 若标明是 CI 只读兼容模式，以 `tools/evidence --check` 与 `./tools/check` 实际要求为准，不假称命令可用），`python3 tools/tasks validate` 通过，`python3 tools/tasks generate --print`（只打印不写文件）与当前看板除本卡状态行外逻辑一致（本卡状态由主控改，分支内看板无需改动）。
- [x] L3 macOS CI：主控授权下将 `feat/T-M3-PRE-03` 普通 push 到 `origin`（禁 `--force`、禁 push `main`），`kernel.yml` 全流程绿：debug 链接对象与 `manifest.py validate --profile debug` 通过、`Build daily profile module objects` 步骤成功且 `daily` 对象列表**不含** `soc/sm8150/gpu-core`（报告给 CI run URL/ID 与证据摘录）。L3 未绿不得合并 `main`、不得标 `done`。
- [x] 证据归档工作区 `调试记录/<YYYY-MM-DD>-b1-gpu-core-single-ring/`（`README.md`、`结论.md`、脱敏 `commands.txt`、host/mutation/CI 日志、`evidence.json` 并校验通过）。

## 执行会话返回报告模板

```text
任务：T-M3-PRE-03
结果：完成 / 阻塞 / 失败
提交：<commit sha>
验证：<./tools/check、./tools/build drivers、模块测试与 6 类 mutation、kernel.yml CI run URL 与结果>
证据/产物：<模块与 manifest 路径、证据目录路径>
未测/遗留：<未接触真机、未验证 GMU/SMMU/页表硬件、GPU 内存核心后续拆卡建议>
```
