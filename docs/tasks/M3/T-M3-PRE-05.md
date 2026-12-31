# T-M3-PRE-05 — B1 选择性引入 ArmSmmu4K 纯 C 4K 页表核心（MIT，进 gpu-core 且保持 debug-only）

- **状态**：done
- **依赖**：T-M3-PRE-03（已验收合入 `main`：`drivers/soc/sm8150/gpu-core` 模块与第 8 个子系统 manifest `kernel/subsystems/gpu/manifest.toml` 已建立，模块仅启用进 `debug` profile，`daily`/`recovery` 不含它）
- **证据**：实现提交 `ffaff74afc9b56338d137ee095dc3bfe377d8da9`（已普通 push `origin/feat/T-M3-PRE-05`），经主控 `--no-ff` 合并入 `main`。GitHub API 核实 L3 `kernel.yml` run `52954508129`（URL `https://github.com/m15971505663/raphael-ios18/actions/runs/52954508129`）与 `host.yml` run `52954508144` 在精确 headSha `ffaff74` 上均 **completed / success**（debug 链接 14 模块含 `ArmSmmu4KPaged.o` 与 `gpu-core`，`manifest.py validate --profile debug` OK；daily 非链接检查 13 模块/27 对象且模块集合不变）。主控独立核验：3 个 vendored 源/头与 LICENSE 共 4 个文件同主控自行下载且核对 `size=3593965`/`sha256=dfe0b02f…` 的 pin 归档**逐字节一致**；`ORIGIN.toml` 与上游 `NOTICE:35-38` 归属一致（`ArmSmmu4K.h` 另记 `UniXNU/ArmSmmu4K` `3ba9245…` MIT 起源，`ArmSmmu4KPaged` 为 TurnipMetal 自有 MIT，`local_modifications=[]`）；合并后 `main` 在 `kernel/ drivers/ boards/ .github/` 下与 `ffaff74` 零差异（仅 `tools/fetch-inputs` 有差异而 `kernel.yml` 不调用它）。主控本地复跑：vendored `.o` 在 `-fno-builtin -fno-stack-protector` 下 `nm -u` 为 0；clang ASan+UBSan 下新 C 测试 96 checks 全过；`test_gpu_smmu4k_import`（5 项，含 6 个源码 mutation 全部编译 rc=0/运行非零命中命名 FAIL 及哈希篡改负例）+ `test_gpu_core_module`（4 项）共 9 项全过；`./tools/build drivers` 14 模块 25/25 不变。合并后干净 `main` 上 `./tools/check`（905 tests across 71 modules）、`tools/evidence --check`、`tools/tasks validate --check-board` 全绿。证据归档 `调试记录/2026-12-31-b1-smmu4k-paged-import/`。
- **未测/遗留**：纯页表数据结构与 TLB 计划/操作序列核心，**无 SM8150 SMMU MMIO/寄存器写入、硬件 TLB 广播/TLBSYNC 时序或 shared-subtree 硬件策略**；ARM LPAE 4K granule 页表格式为架构规范事实，而 SM8150 IOVA 窗口约束、TLB 失效时序与硬件 SMMU 后端注入须后续专项硬件取证；未接触真机/无 L5/L6，不宣称 M3 Gate 通过。后续硬件后端任务应在 `debug` 下把 `ArmSmmu4KPagedPages`/`Runs` hook 接到经来源化取证的 SMMUv2 驱动接口，并独立验证 ASID/TLB 同步时序。远端 `origin/feat/T-M3-PRE-05` 分支保留在 `ffaff74` 未删。
- **目标**：按 ADR-0004 B1 与 `pins/gpu-userland.toml [turnipmetal]`（commit `c84ebbe5011923757825a0e3c980fcba08983913`），把 TurnipMetal `kernel/ArmSmmu4K/` 中已核实**不依赖 IOKit/C++ 运行时、只通过注入 hook 工作**的纯 C 4K stage-1 页表构建核心**选择性引入**到现有模块 `drivers/soc/sm8150/gpu-core/`（独立子目录/文件名，不改动已冻结的 `sm8150_gpu_core` 调度核心源码头），完整保留 MIT 许可/版权/`Origin`/`ORIGIN.toml`，配齐注入式 host C 测试与源码 mutation 测试，并通过真实 macOS `kernel.yml` L3 验证引入后的模块 `.o` 仍零未定义符号且成功链接进 XNU（`debug` 含 `gpu-core`，`daily` 不变）。
- **一句话边界**：只引入纯 C 页表数据结构与 TLB 计划/操作序列核心（最小闭包为 `ArmSmmu4KPaged`），不写 SM8150 SMMU 硬件寄存器、不做 MMIO、不碰 GMU/固件、不改 `modules.toml`、不进 `daily`。

## 已核实来源与门禁事实（主控派发前刚在本机实测/核对）

1. **上游最小闭包实测**（快照位于本机只读参考 `/tmp/opencode/tm`；正式下载必须按 pin 归档并核 `archive_sha256`/`archive_size`，见下）：
   - `kernel/ArmSmmu4K/ArmSmmu4KPaged.c`（MIT）只 `#include "ArmSmmu4KPaged.h"`；`ArmSmmu4KPaged.h` 只 `#include "ArmSmmu4K.h"`；`ArmSmmu4K.h` 只 include `<stddef.h>` 与 `<stdint.h>`（有 `extern "C"` 保护，纯 C 类型与枚举）。
   - 上游 `ArmSmmu4KPaged.h` 头注释明确写该组件“**No MMIO, TLB operation, cache maintenance (only the publish hook), allocation besides the hooks, or libc**”；页分配/释放/CPU 视图/缓存发布/归属查询全部经 `ArmSmmu4KPagedPages` 结构体内的函数指针 hook（`allocate/release/cpu/publish/owns`）注入。主控已实测：
     `gcc -std=c11 -O2 -fno-builtin -fno-stack-protector -Wall -Wextra -Werror` 编译 `ArmSmmu4KPaged.c` 后 `nm -u` 输出**为空（0 个未定义符号）**。（注意：不加 `-fno-stack-protector` 时 Ubuntu 宿主 gcc 默认栈保护会引入 `U __stack_chk_fail` 假象；`kernel/ci_modules.py` 的 `KERNEL_CFLAGS` 本来就带 `-fno-stack-protector` 和 `-fno-builtin`。）
   - **最小 vendor 目标文件（优先就这 3 个，不要扩大到无关文件）**：
     1. `kernel/ArmSmmu4K/ArmSmmu4K.h`（MIT）
     2. `kernel/ArmSmmu4K/ArmSmmu4KPaged.h`（MIT）
     3. `kernel/ArmSmmu4K/ArmSmmu4KPaged.c`（MIT）
     若单独编译这 3 个文件时 `nm -u`（用 `-fno-builtin -fno-stack-protector`）出现非空未定义符号，且未定义符号名只来自同目录 `ArmSmmu4KContext.c` 或 `ArmSmmu4KProgram.c` 定义的纯 C 函数，才可额外引入对应的 `.c` 及其私有 `.h`（同样验证引入后总 `nm -u` 为 0）；若出现任何 libc/编译器运行时（除编译器可能发出的纯内联算术外）或未预期外部符号，**停下排查，不得写 stub 假函数糊弄链接**（AGENTS 禁空桩）。
2. **上游来源与许可归属（`NOTICE` 精确对应关系，必须如实写）**：
   - TurnipMetal `https://github.com/yzddmr6/TurnipMetal` commit `c84ebbe5011923757825a0e3c980fcba08983913`：`kernel/` 与 `tests/kernel/` SPDX 为 **`MIT`**（`NOTICE:11`），`pins/gpu-userland.toml [turnipmetal]` 的 `archive_url` = `https://github.com/yzddmr6/TurnipMetal/archive/c84ebbe5011923757825a0e3c980fcba08983913.tar.gz`、`archive_sha256 = "dfe0b02f0c47c5a4ac8c8b3a3b7aeda0a3896e586a4b2760b9de40fdf73cc607"`、`archive_size = 3593965`（主控已于 2026-12-31 从 GitHub 新下载验证 sha256/size，GitHub commit API 核对 sha 一致）。
   - `ArmSmmu4K` 目录上游 `NOTICE:35-38` 原文要点：`kernel/ArmSmmu4K` 来自 `UniXNU/ArmSmmu4K` commit `3ba92451bd44bb742d11758fbfcd3a446ecad685`（MIT，`kernel/ArmSmmu4K/LICENSE`）的 **ArmSmmu4K.h、ArmSmmu4KContext 与 ArmSmmu4KProgram 的 TLB 维护**；**`ArmSmmu4KPaged` 是该 TurnipMetal 仓库自有的（MIT）**。
     → 因此对这 3 个目标文件：`ArmSmmu4KPaged.h/.c` 的 `Origin` 写 TurnipMetal pin commit；`ArmSmmu4K.h` 按 `NOTICE:35-38` 同时标注 TurnipMetal pin commit 与上游起源 `https://github.com/UniXNU/ArmSmmu4K` commit `3ba92451bd44bb742d11758fbfcd3a446ecad685`（MIT）。
   - **许可文本保留**：把上游 `kernel/ArmSmmu4K/LICENSE` 的完整 MIT 许可证文本逐字保存为本仓文件 `drivers/soc/sm8150/gpu-core/ARM_SMMU4K_LICENSE.txt`（`.txt` 后缀避免触发 `tools/check` 无后缀特殊文件规则；内容是公开标准 MIT 许可证文本，无私有信息）。每个 vendored `.c`/`.h` 第一行保留上游原有 `/* SPDX-License-Identifier: MIT */`，**不得改成 BSD**，不得删除上游文件原有的版权/说明头注释；在保留原注释的前提下可在文件顶部新增一行简短本地来源注释 `/* Origin: TurnipMetal c84ebbe5011923757825a0e3c980fcba08983913 kernel/ArmSmmu4K/<原文件名>（本地未修改或修改见 ORIGIN.toml） */`。
     - **优先零本地修改引入（原样 vendor）**：纯上游原样引入最简单合规；若因 include 路径调整必须改 `#include` 行（如把头放进 `include/` 后用 `"ArmSmmu4KPaged.h"` 原名 include，则连 `#include` 行都不用改！），把任何本地改动逐条写进 `ORIGIN.toml` 并在提交说明列出。**强烈建议不改原文件名、原 include 字符串、原逻辑**：把 `ArmSmmu4K.h` 与 `ArmSmmu4KPaged.h` 直接放在模块现有 `include/` 目录（`include_dirs` 已是 `["include"]`，原样 `#include "ArmSmmu4KPaged.h"` 直接可编译），`ArmSmmu4KPaged.c` 放 `src/arm_smmu4k/ArmSmmu4KPaged.c`（`sources` 加 `"src/arm_smmu4k/ArmSmmu4KPaged.c"`，原文件内部 `#include "ArmSmmu4KPaged.h"` 不用改）。`tools/check` 不限制 SPDX 取值，MIT 原样保留即可通过。
3. **现有精确断言陷阱（已核对，必须同步但不放宽）**：
   - `tests/test_gpu_core_module.py:212` 有 `self.assertEqual(data["sources"], ["src/sm8150_gpu_core.c"])`。本卡往 `module.json` `sources` 增加 vendored `.c` 后，**只允许在这一行期望列表末尾加入新 `sources` 路径字符串**（若按最小闭包只加 `"src/arm_smmu4k/ArmSmmu4KPaged.c"`，则期望变为 `["src/sm8150_gpu_core.c", "src/arm_smmu4k/ArmSmmu4KPaged.c"]`）；`test_gpu_core_module.py` 其它所有行（含 `tests` 断言、`exports` 断言）**零改动**。
   - `module.json` 的 `tests` **不要新增第二项**（保持现有 `gpu_core_host` 原样，`./tools/build drivers` 的 `14 module(s), 25/25 test(s)` 不变）；vendored 核心 C 测试由你新建的 `tests/test_gpu_smmu4k_import.py` 用 Python `subprocess` 编译并直接运行 C 二进制。
   - `module.json` 的 `exports` 保持现有两个头不变（vendored 头作为模块内部头，暂不对其它模块导出）；`depends` 保持 `[]`；`link_check` 保持 `sm8150_gpu_core_init` 与现有 marker 不变（模块链接检查仍对原有核心符号有效，vendored C 函数在 `kernel/subsystems/gpu/manifest.toml` `next_action` 或测试里另行说明）。
   - `boards/raphael/modules.toml` **零改动**（`soc/sm8150/gpu-core` 已只在 `debug`）；`tests/test_module_contract.py` 与 `tests/test_kernel_manifest.py` **零改动**（模块列表未变！）。
   - `kernel/subsystems/gpu/manifest.toml`：`modules` 保持 `["soc/sm8150/gpu-core"]`、`status` 保持 `porting`、`boot_args` 保持 `[]`、`depends` 保持 `["platform"]`；只更新 `host_tests`（加入 `"tests/test_gpu_smmu4k_import.py"` 与新模块 C 测试路径 `"drivers/soc/sm8150/gpu-core/tests/test_arm_smmu4k_paged.c"`）、`next_action` 与 `limits`（说明已 vendor 最小 MIT `ArmSmmu4KPaged` 页表核心但无 SM8150 SMMU 硬件后端/无真机验证、页表格式为 ARM LPAE 4K granule 规范事实而 IOVA 窗口/TLB 时序约束须后续硬件取证）。更新后运行 `python3 tools/evidence --check` 确认 `docs/SUBSYSTEMS.md` 生成块仍一致（`status` 未变所以生成块应不变；若 `--check` 报生成块不一致，运行 `python3 tools/evidence --write-subsystems-md` 并在报告中说明 diff 仅限生成块——正常情况下应零 diff，**不要手改 `docs/SUBSYSTEMS.md`**）。

## 范围（允许改动/新建的文件白名单）

- 修改 `drivers/soc/sm8150/gpu-core/module.json`（**仅 `sources` 数组加入 vendored `.c` 路径**，其它字段不动）；
- 新建 `drivers/soc/sm8150/gpu-core/include/ArmSmmu4K.h`、`drivers/soc/sm8150/gpu-core/include/ArmSmmu4KPaged.h`（原样 MIT vendor）；
- 新建 `drivers/soc/sm8150/gpu-core/src/arm_smmu4k/ArmSmmu4KPaged.c`（原样 MIT vendor；仅在前面第 1 条所述闭包确有必要且已证明纯 C 零未定义符号时，才允许在同前缀下补入 `ArmSmmu4KContext`/`ArmSmmu4KProgram` 对应文件并同步 `module.json` `sources`）；
- 新建 `drivers/soc/sm8150/gpu-core/ORIGIN.toml`（固定结构便于测试解析：顶层 `schema_version = 1` 与 `license_file = "ARM_SMMU4K_LICENSE.txt"`，以及 `[[files]]` 数组表，每条必填键 `path`（模块内相对路径如 `"include/ArmSmmu4K.h"`）、`origin_file`（上游相对路径如 `"kernel/ArmSmmu4K/ArmSmmu4K.h"`）、`url = "https://github.com/yzddmr6/TurnipMetal"`、`commit = "c84ebbe5011923757825a0e3c980fcba08983913"`、`spdx = "MIT"`、`sha256`（入库文件实测 64 位 hex sha256）、`local_modifications = []`；`ArmSmmu4K.h` 额外填 `upstream_origin_repo = "https://github.com/UniXNU/ArmSmmu4K"` 与 `upstream_origin_commit = "3ba92451bd44bb742d11758fbfcd3a446ecad685"`，`ArmSmmu4KPaged.h/.c` 可不填这两个键或在 `origin_note = "authored in TurnipMetal per NOTICE:35-38"` 说明）；
- 新建 `drivers/soc/sm8150/gpu-core/ARM_SMMU4K_LICENSE.txt`（上游 `kernel/ArmSmmu4K/LICENSE` 全文）；
- 修改 `drivers/soc/sm8150/gpu-core/README.md`（**只追加一节“Vendored ArmSmmu4KPaged MIT 核心”说明**：来源、许可/Origin、为何纯 C 可入 XNU 模块、接口通过注入 hook 隔离、未接 SM8150 SMMU MMIO/未真机验证；原有章节文字不动）；
- 新建 `drivers/soc/sm8150/gpu-core/tests/test_arm_smmu4k_paged.c`（纯 C11 host 测试，`<stdio.h>` 可用于测试打印 `FAIL <name>`，命名检查风格参考 `test_gpu_core.c`）；
- 修改 `tests/test_gpu_core_module.py`（**仅限第 212 行 `self.assertEqual(data["sources"], ...)` 那一行的期望列表**加入新 `.c` 路径；若因最小闭包确需 >1 个 `.c` 也是在这一行列表加对应元素）；
- 修改 `kernel/subsystems/gpu/manifest.toml`（仅 `host_tests`、`next_action`、`limits`，限制条件如上）；
- 新建 `tests/test_gpu_smmu4k_import.py`（纯 Python 标准库 unittest，编译运行 vendored C 测试、验证 vendor 完整性/Origin/nm -u 与源码 mutation 负例；会被 `./tools/check` 自动发现）。

**除上述白名单外任何文件零修改**：绝不改任何任务卡、`docs/TASKS.md`、`docs/STATUS.md`、`docs/SUBSYSTEMS.md`（`--check` 若一致则不动）、`tests/test_tasks_board.py`、`boards/raphael/modules.toml`、`boards/raphael/board.toml`、`pins/`、ADR、`tools/`、`kernel/` 下除 `kernel/subsystems/gpu/manifest.toml` 外的任何文件、`src/sm8150_gpu_core.c`、原有 `include/sm8150_gpu_*.h`、原有 `tests/test_gpu_core.c`。状态由主控统一维护。

## 上游源码获取与核对（防止拿错版本或污染 worktree）

- `T-FW-07` 正在并行给 `tools/fetch-inputs` 加 `[turnipmetal]` 支持，**本卡不要调用尚未合并的 fetch-inputs 新逻辑**，直接在本任务临时目录用 `curl` 下载 pin 的 `archive_url`（若直连慢可单条命令临时 `HTTPS_PROXY=http://127.0.0.1:7897`），核对下载文件的 **`stat` 大小 == `3593965`** 与 **`sha256sum` == `dfe0b02f0c47c5a4ac8c8b3a3b7aeda0a3896e586a4b2760b9de40fdf73cc607`**，然后解包到临时目录，只把上面允许的 MIT 文件复制进 worktree（解包外层目录名是 `TurnipMetal-c84ebbe5011923757825a0e3c980fcba08983913/`）。也可对比 `/tmp/opencode/tm` 同名文件 sha256 应完全一致；完成后清理临时下载/解包目录。
- `tests/test_gpu_smmu4k_import.py` 在**普通 CI 无网络/无上游归档环境**运行：**vendored 文件一律从核对过 sha256 的上游归档逐字节原样复制，不插入任何本地注释行**（保持原 SPDX `MIT` 行即可，`local_modifications = []`）；来源信息全部由 `ORIGIN.toml`、`ARM_SMMU4K_LICENSE.txt` 与 `README.md` 承载。Python 测试离线校验 `ORIGIN.toml` 的字段/commit/spdx/sha256 与仓内文件实际哈希一致（抓“vendor 文件被悄悄改动但没同步来源哈希”的缺陷）及 `pins/gpu-userland.toml` 中 `[turnipmetal].commit` 一致。

## 测试必须能失败（强制项）

1. `test_arm_smmu4k_paged.c` 用纯 C 实现 mock `ArmSmmu4KPagedPages` hook（测试内静态页池：比如 256 个固定 4 KiB 页缓冲区，物理地址模拟为 4 KiB 对齐的测试常数地址，`publish` 记录调用次数并可注入第 N 次失败，`owns` 查询页池归属）与收集 TLB plan 的读取，覆盖并命名断言（每条打印 `FAIL <name>`）：
   - `prepare` 建立 root：配置非法（如 `input_bits` 非 32/39/40..48 合法档、`output_bits` 非法、hook 缺函数指针、space 未清零/已 prepared）拒绝且不改变状态；`publish` 在 root 发布失败时进入 poisoned 且后续变更拒绝；
   - `map`/`reserve`+commit 路径：`input_bits` 内合法 IOVA 与 4 KiB 对齐物理 run 映射后叶子项包含有效位/属性位且 `cpu` 视图与实际表页一致；未对齐物理地址、跨越空间边界、落在已有 owned table page 上的非法 run、与已有映射重叠被拒绝（读上游 `ArmSmmu4KPaged.c` 真实返回码/语义写断言，不猜枚举值）；
   - **Reservation 分配失败原子回滚**：限制 mock 分配器在第 K 次分配失败，验证失败 reserve/map 后 `pages` 已分配计数回滚（无页泄漏）且页表未写入半链接状态；
   - **属性编码**：`ArmSmmu4KPagedLeaf` 对 read-only/write、writeback NC/WB、shareability outer(2)/inner(3)、Execute 位（不可执行 `3<<53` 位）与 Privileged 位的编码符合源码契约（用预期掩码断言，负向位不串扰）；
   - `unmap` 精确匹配与 TLB 计划：`ArmSmmu4KPagedTlbPageLimit`（512）以内产生逐页计划、超过阈值或未链接表需要 walk 失效时切到 ASID 计划；unlinked 空表在 `Release`（TLBSYNC 完成后）之前不归还分配器页（用页池 live 计数断言）；属性不符（expected attrs 不匹配）拒绝；
   - `hollow`/shared subtree（若核心 API 含 `LinkShared`/`Retire`/`Trim`/`Teardown`，按上游头契约选至少 `Teardown` 后页池 live 计数归零或明确归还项验证，全部资源清理后 `live_objects`/mock 页池在租页为 0）。
   具体函数名/签名一律先读 `ArmSmmu4KPaged.h` 真实声明再调用。
2. `tests/test_gpu_smmu4k_import.py`：
   - 校验 `ORIGIN.toml` 用 `tomllib` 可解析、覆盖全部 vendor `.c/.h` 文件、`local_modifications` 全为 `[]`、每文件 `commit` 等于 `pins/gpu-userland.toml [turnipmetal].commit`（`c84ebbe5011923757825a0e3c980fcba08983913`）、每文件 `spdx == "MIT"`、每文件 `sha256` 与磁盘文件一致（对应变异负例：在临时副本改动任一 vendor 文件字节 → 哈希校验函数必须报错/断言失败）；`ARM_SMMU4K_LICENSE.txt` 存在且与上游 `kernel/ArmSmmu4K/LICENSE` 一致并包含 `"Permission is hereby granted, free of charge"`；
   - 用 `-std=c11 -O2 -fno-builtin -fno-stack-protector -Wall -Wextra -Werror` 编译 vendored 全部 `.c` 为 `.o` 并跑 `nm -u`，断言 stdout 去除空白后为 **空字符串**（证明 XNU 无运行时依赖链接安全）；
   - 编译并运行 `test_arm_smmu4k_paged.c`（链接 vendored 核心 `.c`）rc=0 且输出 `ok` 摘要；
   - **源码 mutation 测试 ≥5 个**（在 `tempfile.TemporaryDirectory` 复制 vendored `.c` 到临时目录做精确唯一锚点替换，断言 `source.count(old)==1`，用上述 C flags 编译「变异 `.c` + 测试 `.c`」，断言编译 rc=0 且 C 二进制运行 rc!=0 且输出含指定 `FAIL <check_name>`）：
     建议选（实际锚点先从你 vendor 的 `ArmSmmu4KPaged.c` 源码里读准真实代码行再定）：(a) `ArmSmmu4KPagedLeaf` 去掉权限/属性某关键位（如去掉 writeback 位或权限位）；(b) 跳过物理地址 4K 对齐检查；(c) 跳过 reservation 分配失败时的已分配页回滚释放；(d) 去掉 unmap 期望属性不匹配检查；(e) 把 TLB 页数阈值比较改坏（如 `>` 改 `<=` 或阈值逻辑反相使页数阈值失效）。锚点在运行前先小脚本自测确认命中预期测试名。

## 非目标 / 红线

- 不接触手机、不调用 `tools/device`、不运行 `fastboot`/`adb`；不实现 SM8150 SMMU MMIO 寄存器写入、TLB 硬件广播、固件或 GMU；不声明真机 SMMU 可用或 M3 Gate 通过。
- 不把 `GpuMemory`/`GpuSpace` C++/IOKit 类 vendor 进本卡（`ArmSmmu4KPaged` 页表核心之外的一律不引）；不新增 boot-arg、不新增 `manifest.toml` 字段、不改 `modules.toml`、不改 `daily`/`recovery`。
- 不改 `src/sm8150_gpu_core.c`、原 `sm8150_gpu_*.h`、`test_gpu_core.c`；vendored 文件逐字节原样复制（本地说明只写 `ORIGIN.toml` 与 `README.md`/`ARM_SMMU4K_LICENSE.txt`）。
- git 文件文本禁含 `/home/`、`/Users/`、废弃旧仓全名 `UniXNU-raphael-iOS18-K20Pro`/`UniXNU-raphael-next`（注意 `UniXNU/ArmSmmu4K` 不含 `-raphael-` 是合法来源名）、sudo 口令、私钥、序列号/MAC；不提交归档 tarball 或 `.o` 二进制（`FORBIDDEN_SUFFIXES` 禁 `.zip/.tgz` 等）。新文件先 `git add` 再跑 `./tools/check`。

## 验收与 L3 CI（合并硬门槛）

- [ ] `git diff --name-only main...HEAD` 严格落在上述白名单内（含对 `tests/test_gpu_core_module.py` 仅 `sources` 一行期望更新）；`src/sm8150_gpu_core.c`、原头文件、`test_gpu_core.c`、`modules.toml`、`test_module_contract.py`、`test_kernel_manifest.py`、`tests/test_tasks_board.py`、任务卡与 `TASKS.md` 零改动；`git status --porcelain` 干净。
- [ ] vendored 文件与上游 pin 原文件 `sha256` 逐字节一致（报告中列出 3 个（或最小闭包内全部）文件的 sha256 供主控核对），`ORIGIN.toml` 与 `ARM_SMMU4K_LICENSE.txt` 完整准确。
- [ ] `python3 tests/test_gpu_smmu4k_import.py`（或 `python3 -m unittest -v tests.test_gpu_smmu4k_import`）全绿，含 `nm -u` 为 0 证明、哈希一致性负例与 ≥5 个源码 mutation 全部被命名断言击杀（报告列出每个 mutation 的编译 rc 与失败 check）；原 `tests/test_gpu_core_module.py` 与 `./tools/build drivers` 全绿（14 模块 25/25 测试）。
- [ ] 新文件 `git add` 后 `./tools/check` 全绿；`python3 tools/tasks validate --check-board` 通过（分支内未改卡状态，应与看板一致）；`python3 tools/evidence --check` 通过。
- [ ] **L3 macOS CI 绿**：按下方 push 授权推 `feat/T-M3-PRE-05` 后，`kernel.yml` 在该分支 head sha 上 `completed/success`（含 `soc/sm8150/gpu-core` 链接进 XNU 与 `manifest.py validate --profile debug` 通过、`daily` 非链接检查通过且 `daily` 对象模块数仍为 13），`host.yml` 在同一 head sha 上 `completed/success`。`userland.yml` 若触发也记录结论。
- [ ] 证据归档工作区 `调试记录/<YYYY-MM-DD>-b1-smmu4k-paged-import/`（今天日期 `2026-12-31`：`README.md`、`结论.md`、脱敏 `commands.txt`、`logs/`、`evidence.json`——若写 `date` 用 `"2026-12-31"`、`topic` 用 `"b1-smmu4k-paged-import"`，并通过主仓 `tools/evidence --check --evidence-dir` 验证且无新增 warning）。

## push 授权与 CI 等待纪律（主控给定）

- 工作目录仅限主控创建的 worktree `/home/zengfan/文档/默认项目/k20pro/worktrees/T-M3-PRE-05`（分支 `feat/T-M3-PRE-05`），每次 shell 显式传 `workdir`。
- 允许且需要普通 push **仅限** `feat/T-M3-PRE-05` 到 `origin`（`https://github.com/m15971505663/raphael-ios18.git`）：`git push -u origin feat/T-M3-PRE-05`（追加修复也普通 push 同一分支；严禁 `--force`、严禁推 `main`、严禁 tag/Release）。git 凭证走 `gh auth git-credential`；网络超时可在单条命令临时加 `HTTPS_PROXY=http://127.0.0.1:7897`。
- 本卡改 `drivers/**` 与 `kernel/subsystems/**`，会触发 `kernel.yml`（macOS 实测约 16 分钟，正常耗时）与 `host.yml`。用 `gh run list -R m15971505663/raphael-ios18 --branch feat/T-M3-PRE-05 -L 10 --json databaseId,workflowName,headSha,status,conclusion,url` 匹配当前 push 的 `headSha`，分段执行 `timeout 540 gh run watch <id> -R m15971505663/raphael-ios18 --exit-status --interval 30`：返回码 124 只是本地等待窗口超时，**不是 CI 失败**，继续用 `gh run view` 查状态并续等，不要空提交重推取消 CI。失败则 `--log-failed` 定位并在本卡范围内修复重跑；非代码基础设施阻塞如实报 `blocked`。
- 返回固定报告：任务 / 结果 / commit sha 与 head sha / 验证（含 mutation、nm -u、CI run ID/URL/headSha/conclusion）/ 证据路径 / 未测与遗留。不合并 `main`。
