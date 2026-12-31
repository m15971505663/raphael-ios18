# GPU（TurnipMetal / Adreno 640）主机侧架构与调度核心预研（T-M3-PRE-01）

> 日期：2026-12-31  
> 任务：`T-M3-PRE-01`（纯主机侧预研；不接触真机、不改 `daily`/默认内核路径、不声称任何 Gate 通过）。  
> 交付：本报告、`tests/gpu_pre/` 单环调度契约模型、`tests/test_gpu_pre_research.py`；证据归档见 `调试记录/2026-12-31-gpu-pre-research/`。  
> 来源说明：TurnipMetal 部分基于本机只读快照 `c84ebbe5011923757825a0e3c980fcba08983913`（`VERSION = 1.1.0`，2026-12-29 拉取）；2026-12-31 观察到上游 `main` 已前进到 `13d1782c909ceb9c2be45ab45d6e3fd8f5826193`，两者差异未在本次预研中逐一复核，正式 pin 时须重新固定并记录。Apple iOS 18.7.8 结论来自本机 gitignored T-M2-18 rootfs 镜像的只读静态提取（未改 IPSW/rootfs，未提交任何 Apple 二进制或完整转储）。

---

## 0. 结论摘要

1. **TurnipMetal 是可用的架构蓝本和部分内核核心来源，但不是可直接落到 Adreno 640 + iOS 18.7.8 的驱动包。**
   - 内核侧 `kernel/`（MIT，`ArmSmmu4K`/`Adreno830` 来源已记录）的内存/驻留/稀疏/SMMU 页表/时间线逻辑与芯片解耦，主机测试在 Linux 上全过；但调度核心默认契约是 **4 个硬件命令环 + Desktop 可中途抢占 + `tick` 空 job 让路探针**（`kernel/GpuHardware.h:14,18`、`kernel/GpuScheduler.h:49`），在 a640 上默认不成立。
   - 用户态 `driver/`、`backend/`、`compiler/` 面向 a8xx（`shader_abi.h:15` `chipID = 0x44050001`）、macOS 26/27（`tools/metal_driver.py:20,23,62`、`driver/MetalSPI.h:2`）并含 Metal 4 协议/20 个 `driver/metal4` 文件；A6XX 的 compute/push-constant 寄存器地址与 A8XX 不同（`a6xx.xml` 对照见 §4），不能按“改 chipID 两个常量”移植。
2. **本机 iOS 18.7.8 只读静态预检给出三个关键结论（详见 §5）**：
   - iOS 18.7.8 的 Metal 驱动加载路径使用 `MetalPluginName` / `MetalPluginClassName` 属性与 `/System/Library/Extensions`、`.bundle`、`IOAcceleratorES` 服务名，并存在 `getMetalPluginClassForService`、`MTLIOAccelServiceGlobalContext`、`MTLIOAccelServiceDescriptor` 与 `_MTLDevice`/`MTLIOAccelDevice`/`IOGPUMetalDevice` 类；其具体加载/entitlement 行为仍需后续反汇编或真机验证。
   - iOS 18.7.8 共享缓存中**不存在**公共 Metal 4 类/协议（`MTL4CommandQueue`、`MTL4CommandBuffer`、`MTL4Compiler`、`MTL4CommandAllocator`、`MTL4RenderCommandEncoder`、`MTL4ComputeCommandEncoder`、`MTL4ArgumentTable`、`MTLTensor` 均 0 命中），故 `MetalSPI.h`/`driver/metal4` 属于 macOS 27.3 面向内容，必须裁剪。
   - iOS 18.7.8 共享缓存含导出符号 `_MTLCompilerCreate`、`_MTLCompilerDelete`、`_MTLCompilerBuildRequest`、`_MTLCompilerBuildRequestWithOptions`、`_MTLCompilerBuildRequestWithSerializedBitcode`、`_MTLCompilerReleaseReply`；TurnipMetal `compiler/plugin.cpp` 的 4 个入口名称与其中 4 个**同名对应**；但参数 ABI、`CompileKey`、`bitcodeVersion`/`serviceFlags` 尚待验证（`shader_abi.h:21` 的 `32023` 恰与 iOS 18.7.8 `MTLCompiler.framework/Versions/32023` 目录同名，且同框架还存在 `Versions/32024`）。
3. **调度核心必须二选一（先取证再定稿）**：在真机确认 raphael 的 Adreno 640 revision/patchid 是否具备 `ADRENO_PREEMPTION` 前，正式 M3 内核核心应按**单环 + job 边界优先级**设计（本任务已给出可编译/可测模型与裁剪文件/测试清单）；若真机支持并可实现 a6xx preemption，则可保留 TurnipMetal 的 4 环抢占契约，核心调度无需改。
4. **路线建议**：优先保持 ADR-0004 的自研主线，但允许在用户确认后**按文件许可选择性引入 TurnipMetal `kernel/` 可移植核心（MIT）**并记录 `Origin`/pin；**暂不整套引入 `driver/`/`backend/`/`compiler/`**（a8xx/ macOS 26/27/ Metal 4 依赖太多且 iOS 18.7.8 编译器 ABI 未验证）。Mesa 基线：若不引入 TurnipMetal 后端/编译器，维持现 pin `mesa-24.3.0`；若引入，则必须另立 pin 到其 `4104022…` + LLVM 21.1.8，并把它与 T-M2-10 用户态工具链的 LLVM 19.1.0 pin 解耦/复验。
5. **仓库形态**：继续在本仓 worktree 特性分支先行，不另开独立仓；正式 M3 前由主控增补 `gpu` 子系统 manifest、`module.json` 与后续任务卡（见 §7）。本次预研不修改 ADR、pin、manifest、`modules.toml`。

---

## 1. 上游关系、许可与 pin 矩阵

### 1.1 项目关系与快照

| 项目 | 关系与证据 | 本次审查快照 |
|---|---|---|
| `https://github.com/yzddmr6/TurnipMetal` | 作者 `yzddmr6` 与 `onepluspad-2pro-macos` 相同；`VERSION=1.1.0`，README 声明面向 Adreno 830（SM8750）/macOS，支持 Metal 3/4；本仓 ADR-0004 所引“`onepluspad-2pro-macos` 的 TurnipMetal 式”栈的独立上游正式仓库 | `c84ebbe5011923757825a0e3c980fcba08983913`（2026-12-29 获取，2026-12-31 观察上游 HEAD 已为 `13d1782c909ceb9c2be45ab45d6e3fd8f5826193`，未复核差异） |
| `https://github.com/yzddmr6/onepluspad-2pro-macos` | 本地只读参考 checkout `8ba1bacd308cd8c9f370867ffa0f331450a854c4`（release 0.17.0，2026-12-26），含 `userland/metal/{driver,backend,compiler,mesa}` 与 `drivers/soc/gpu/Sm8750Gpu`（面向 Adreno 830/SM8750）；上游 HEAD 2026-12-31 为 `f54fbf6c57a8a744725562eb211d82712d6c9869` 未复核 | 本地 `8ba1bac`（只作参考，不作为本仓输入/复制源） |
| `https://github.com/AristraHane/AetherMetal` | 第三方把 TurnipMetal 移植到 **iOS 27 + Adreno 840（SM8850，a8xx）**；README/PORTING 说明其只覆盖第七/八代 Adreno、需 `GPU_SPARSE`/`GPU_SWAP_EVENTS` 等内核选项、不支持 A640；本次只读其 README/PORTING（2026-12-31 HEAD `02e1f93e46c671e743d5e50bde79a073743c7cb0`），未复用其代码 | 只作 iOS/Adreno 移植风险对照 |
| 本仓 | `docs/adr/0004-gpu-turnipmetal-style.md`（2026-12-28）；`pins/gpu-userland.toml` 目前锁 Mesa `mesa-24.3.0`（tag object `ae41063c…`，commit `f1f246cfda65eff82fba3be1caf2d23bdeda60cc`）与 LLVM `19.1.0`（`a4bf6cd7…`），`prebuilt_binaries_allowed=false` | 未修改 |

### 1.2 TurnipMetal 许可与来源矩阵（来自其 `NOTICE` + 各目录 SPDX，未改动）

| 路径/内容 | 许可 | 来源/commit | 本仓使用建议 |
|---|---|---|---|
| 原创 `driver/`、`backend/`、`compiler/`、工具等 | BSD-2-Clause-Patent | `yzddmr6/TurnipMetal`（`NOTICE:8-12`、根 `LICENSE`） | 若引入任何文件：保留版权/许可全文，逐文件 SPDX，并在 `ORIGIN.toml`/提交信息写 `Origin: https://github.com/yzddmr6/TurnipMetal @ <commit> <path>` |
| `kernel/`、`tests/kernel/` | MIT | 同仓（`NOTICE:11`）；`kernel/` 大部分衍生自 `Shad0w23333/Adreno830` commit `1a1321056ffc5428ae925f4680093718b46ca7c2`（MIT，`NOTICE:40`） | 可作为独立 MIT 文件引入；若只引入 `kernel/` 核心，`ORIGIN.toml` 同时列原项目与上游起源 commit |
| `kernel/ArmSmmu4K` | MIT | `UniXNU/ArmSmmu4K` commit `3ba92451bd44bb742d11758fbfcd3a446ecad685`（`NOTICE:35-38`、该目录 `LICENSE`） | 需保留 `ArmSmmu4K/LICENSE` 与 origin；接入 SM8150 SMMU 前核对 stage-1 格式/TLB 序列 |
| `mesa/` 补丁系列（`mesa/series` 63 个有效补丁） | MIT（与 Mesa 文件同许可） | TurnipMetal pin 的 Mesa commit `410402205e4a54f6b596f30afbfa48903b2a574b`（`pins/mesa.lock.toml`、`NOTICE:18-21`）；补丁 `0006`（lenzhang/UniXNU-xiaomipad8pro `2438556c…`）、`0007`/`0010`（Droid-VM/UniXNU `527b8b7a…`）有 `Origin:`，且 `0007` 另有 Thxsry/unixnu-elden `07f558…`（`NOTICE:22-27`）；`0034`–`0036` 基于 AetherMetal `7b8ad463…`（`NOTICE:21-30`） | 不能整包套到 `mesa-24.3.0` 或 a640；逐补丁筛选 a6xx 相关项并保留 `Origin:` 与 SPDX |
| 编译器内嵌 LLVM 21.1.8 bitcode reader | Apache-2.0 WITH LLVM-exception | LLVM release archives（`pins/metal-compiler.lock.toml`，sha256 记录于该文件） | 若引入须锁该 LLVM 版本/归档哈希；与本仓 T-M2-10 的 LLVM 19.1.0 工具链分账 |
| `tools/Dockerfile` 及容器构建输入 | **GPL-2.0-only**（`tools/Dockerfile`；`NOTICE:13,44-47` 还列 apple-libtapi/Apple libdispatch/cctools/apple-codesign 等外部构建输入） | 改编自 GunyahVM 容器等 | **只作构建环境参考，禁止把 GPL 文件混入驱动/内核/用户态代码**；不复制进本仓源码树 |

**预编译二进制政策**：本仓 `pins/gpu-userland.toml:13` `prebuilt_binaries_allowed = false`；TurnipMetal Release 的 `TurnipMetal.bundle` 等预编译产物**不得直接使用**，只能从固定 commit 的源码按许可构建；Apple SDK/私有二进制按既有规则放 gitignored `inputs/`，不提交。

**来源核验方式**：TurnipMetal 快照以 GitHub tarball main + commit API 核对；本仓已有 pin 的 `verified_with` 使用 `git ls-remote`；若后续新增 pin，建议在 `pins/gpu-userland.toml` 的条目中写 `verified_with = "git ls-remote <url> refs/heads/main 或 tag + 本机解包 commit 校验"`。注意 `ADR-0007` 提到的 `tools/upstream-diff` 当前仓库**不存在**，不要把它写成现成流程。

---

## 2. 路线对比与 ADR-0004 / `pins/gpu-userland.toml` 修订提案

> 以下均为**提案文本，供用户/主控决策**；本次任务未改 ADR、pin 或架构文档（`docs/adr/` 文件数与 ADR 编号同时受 `tests/test_tasks_board.py` 约束，正式修改应由专门任务执行并同步测试）。

### 2.1 路线比较

| 路线 | 内容 | 工作量/风险 | 许可/可维护性 | 结论 |
|---|---|---|---|---|
| **A：纯自研 TurnipMetal 式（维持 ADR-0004 字面）** | 仅参考 TurnipMetal 架构与测试方法，不引入其代码；内核调度/内存核心、用户态 driver/backend/compiler 全部自研 | 最大；但可先用 `GpuMemory/GpuResidency/GpuSpace/ArmSmmu4K` 的设计契约和本任务单环模型起步；用户态 a640 命令流与 AIR 编译需自研 | 最干净；无第三方代码义务 | 若用户坚持“完全自研”可走；建议至少复刻其 `GpuHardware.h`/`gpu_abi.h` 分层思想与主机测试法（本项目已用单环模型固定契约） |
| **B1：选择性引入 MIT 内核核心 + 自研调度/硬件驱动/用户态** | 引入 `kernel/` 中可移植核心（内存/驻留/`GpuSpace`/`ArmSmmu4K`/`GpuTimeline`，MIT，约 2.9k 行含 ArmSmmu4K）；调度按本预研改为单环（或真机确认抢占后保留 4 环）；GMU/HFI/zap/CP/SMMU 驱动自研；`driver/backend/compiler` 自研或后续再决策 | 中；内核核心主机测试已证明可移植（Linux x86_64 通过 ASan/UBSan），省去大段内存生命周期实现 | MIT，记录 `Origin`/`ORIGIN.toml` 即可；注意 ADR-0004 措辞需由“自研”改为“TurnipMetal 式架构，允许按许可引入第三方核心” | **推荐优先评估**（尤其若想缩短 M3 内核核心周期）；需用户确认 ADR 修订 |
| **B2：引入 TurnipMetal 用户态 driver/backend/compiler（连 Mesa 补丁）** | 在 B1 上再引入 BSD-2-Clause-Patent 的 userland 栈与 Meson 构建、63 个 Mesa 补丁、LLVM 21.1.8 BitReader；适配 a640 + iOS 18.7.8 SPI | 高：`shader_abi.h`/寄存器包是 A8XX/macOS 26/27 专用，Metal 4/`MetalSPI.h` 需整套重写，`driver/Plugin.mm` 面向 `IOGPUMetalDevice initWithAcceleratorPort:` 与 macOS IOGPU；iOS 18.7.8 编译 ABI/`serviceFlags` 未验证 | BSD/MIT 可引入，但工程与验证风险远高于收益 | **本阶段不建议**；先完成 §7 的 iOS 18.7.8 SPI/编译 ABI 取证与 a640 后端/编译器预研，再决定是否复用部分文件 |

### 2.2 ADR-0004 修订提案（草案，勿直接落盘）

- 将“用户态 `userland/gpu/` 按四层自研/组织”改为：
  - 保留“TurnipMetal 式四层（内核核心 / Metal driver / Adreno backend / AIR→机器码 compiler）与共享 ABI 头”架构；
  - 允许按文件许可（BSD-2-Clause-Patent/MIT，或经用户批准的其它明确许可）引入有明确来源与 commit pin 的第三方实现，以 `Origin:`/`ORIGIN.toml` + 每文件 SPDX + `pins/gpu-userland.toml` 记录；禁预编译黑盒与 GPL 构建文件混入。
  - 明确内核调度契约需以真机 GPU revision/feature 证据为准：**a640 无抢占时采用单环 + job 边界优先级 + `progress()` 挂死检测**；只有取证确认 preemption 可用才采用多环中途抢占契约；`GpuRings` 的硬件前提不再是“无条件 4 环”。
  - 用户态 SPI/ABI 须以目标系统 **iOS 18.7.8** 的 `Metal.framework`/`MTLCompiler` 静态与真机取证为准，不沿用 macOS 26/27/Metal 4 假设。
- 后果中补充：引入第三方核心后需要独立的主机测试与 mutation 基线（参考本任务 `tests/gpu_pre/` 模式），以及上游差异跟踪（`tools/upstream-diff` 需先实现或至少保留 patch/commit 记录）。

### 2.3 `pins/gpu-userland.toml` 修订提案（草案，勿直接落盘）

若用户选择 **B1/B2**，建议新增（选择 A 则仅需把 TurnipMetal 作为参考来源记录，不必新增 vendor pin）：

```toml
[turnipmetal]
name = "TurnipMetal"
url = "https://github.com/yzddmr6/TurnipMetal"
commit = "c84ebbe5011923757825a0e3c980fcba08983913"   # v1.1.0 reviewed snapshot; re-pin after diff review
license = "BSD-2-Clause-Patent (original); MIT (kernel/, tests/kernel/, mesa patches)"
origin = "kernel/, gpu_abi.h, shader_abi.h, tests/kernel/"
verified_with = "GitHub tarball + commit API; re-verify commit and license files before use"
```

- **Mesa 基线选择**：
  - 若只引入 `kernel/`（B1）或自研 backend/compiler：**维持 `pins/gpu-userland.toml` 现有 `mesa-24.3.0` / commit `f1f246cf…` 作为参考/pin**，待正式 backend/compiler 任务按其所需 freedreno/ir3 API 再决定是否升级。
  - 若引入 TurnipMetal `backend/`/`compiler/`（B2）：必须同时把 GPU Mesa 参考升级到其 `pins/mesa.lock.toml` 的 `410402205e4a54f6b596f30afbfa48903b2a574b` 并逐补丁筛选 `mesa/series`（63 个中大量 a8xx 光追/mesh/autotune/LRZ/GMEM 项与 a640 无关或需核查）；不能混用 `mesa-24.3.0` 的 Turnip/ir3 结构与 a8xx 编译产物。
  - 若仅把 `mesa-24.3.0` 用于参考代码、实际以自研 backend/compiler 为主：在 pin 中明确 `reference_paths` 与不启用的理由，不要让 pin 的“构建来源”含义漂移。
- **LLVM 基线选择**：
  - 当前 `pins/gpu-userland.toml [llvm]` 的 `19.1.0` 同时被 T-M2-10 用户态工具链（clang/ld64.lld）共享（`pins/gpu-userland.toml:30-32` 注释），且已为 T-M2-19 验证；**不应仅因 GPU 直接改全局 LLVM 到 21.1.8**。
  - TurnipMetal `compiler/` 依赖 LLVM 21.1.8 的 BitReader/静态库（`pins/metal-compiler.lock.toml`）。若引入其 `compiler/`，建议在 pin 中把 GPU 编译器 LLVM 单独成节（如 `[gpu-compiler-llvm]`），保留用户态工具链 LLVM 19.1.0，并分别记录 release URL/sha256/size（其 lock 已含 `llvm`/`cmake`/`third-party` 归档哈希可作初值，须按本仓规则重新核验）。
  - 若自研 compiler 选择 LLVM 版本：优先评估与工具链共用 19.1.0 的可行性（减少下载/构建矩阵）；若 AIR 解析需要较新 BitReader API，再单独立项升级并重跑 T-M2-10/19 验证。

---

## 3. 内核核心取舍清单（`kernel/` 与 a640 适配）

### 3.1 可直接作为参考/候选复用的模块（与抢占无关）

以下主机测试已在 Linux x86_64（gcc 13.3 / clang 18.1.3，`-DGPU_HOST_TEST -std=c++23 -Wall -Wextra -Werror -fsanitize=address,undefined`）实际编译通过并 10/10 稳定：`gpu-device`（34 函数/256 CHECK）、`sparse-memory`（9 函数/76 CHECK）、`page-tables`。

| TurnipMetal 文件（`kernel/`，除注名） | 职责 | 可复用点 | 必须改/核的耦合点 |
|---|---|---|---|
| `GpuMemory.h/.cpp`（167 行） | BO 内存分配/映射/wire/purgeable | 与 `GpuSpace` 的映射与 CPU 缓存属性封装、主机 mock 可测 | `GpuMemory.h:10` `GpuPageSize=4096`；错误码/IOKit 描述符接口需按本仓模块封装 |
| `GpuResidency.cpp`（418 行） | 预算、`render_reserve`、BO 状态、Surface 页按需驻留、回收 | 预算/回收/稀疏绑定生命周期与主机测试可复用 | `owner->used` 公平时间来源在单环调度改为 core 计 job 时长（见 §3.3 取舍）；`GpuDevice::work` 等调用需匹配新调度 |
| `GpuSpace.h/.cpp`（336 行）+ `ArmSmmu4K/`（`ArmSmmu4KPaged.c` 631 行等） | GPU 地址空间、64KiB/4GiB 约束、按需 4K LPAE stage-1 页表、reserve/commit/TLB plan | 页表核心纯 C + 注入分配器/发布回调，主机可测；SMMU 接管边界清晰 | `GpuSpace.cpp:7` `PoolAlign=0x10000` 与 `Line=1<<32`（注释称 firmware 不能跨 4GiB）是 a8xx 固件假设，**必须按 A640 Linux/实测复核**；`ArmSmmu4K` 需匹配 SM8150 SMMU stage-1 寄存器/格式与 TLB 维护序列（不要越过自己模块写别人寄存器） |
| `GpuTimeline.h`（84 行） | 事件/队列时间线、slot 唤醒 | `GpuSlots`/共享页唤醒/`advance` 机制可借鉴 | 移除 `promised[GpuRings::Count]`（单环不需要）；`GpuPageBytes` 共享页布局/ABI 版本需随 `gpu_abi.h` 变动 |
| `GpuDevice.h/.cpp`（部分） | 句柄表、提交/恢复框架、描述统计 | 对象/句柄/恢复/refcount 风格可参考 | `GpuDevice.cpp:634` `describe()` 的 `ring switches` 统计随 `switches()` 移除；设备 ABI 版本需更新 |
| `GpuCache.cpp`（51 行） | arm64 cache 维护、pmap 属性 | 可作 raphael XNU cache 维护参考 | `GpuCache.cpp:13-15` 校验 `PAGE_SIZE==GpuPageSize`、`vm_map_page_size(kernel_map)==GpuPageSize`、TCR TG0/TG1=4KiB；`ctr_el0` 线大小运行时取；需在 raphael XNU 核验页大小/缓存一致性 |
| `GpuSurfaceCache.cpp`（63 行）/`GpuUserClient.cpp`（273 行）/`GpuWindows.cpp`（147 行） | IOSurface 设备缓存同步、IOUserClient 方法分发、macOS 窗口 | 仅作接口参考 | `GpuSurfaceCache.cpp:11` `__builtin_ptrauth_type_discriminator(DeviceCacheControl)==0xf8d7` 与 `GpuUserClient.cpp:19-23` 硬绑的 `IOSurface.kext` mangled 符号（`__ZN9IOSurface25deviceCacheForAcceleratorEPvjj` 等）须对照 raphael iOS 18.7.8 的 IOSurface 二进制；`GpuWindows` 是 macOS OpenGL 窗口支持，iOS 18.7.8 可裁剪；`IOUserClient` 需适配本仓 `drivers/` 外部模块静态链接形态而非独立 kext |
| `gpu_abi.h`（115 行）/`shader_abi.h`（287 行） | 用户态↔内核 ABI、编译器↔driver 共享契约 | 版本握手（`GpuAbiVersion=2` + `GpuOpenType`）、`shader_abi.h` 哈希进着色器缓存 key 的思想可保留 | `gpu_abi.h:37` `GpuPageBytes=16384`；`gpu_abi.h:46` `GpuClockTicks=12, GpuClockNs=625`（假设 GPU 19.2MHz 对 CPU 24MHz）；本仓 `docs/STATUS.md` 记录 ADT `timebase=19200000` 与本仓 `mach_absolute_time` 时基需实测；**必须改为由 `mach_timebase_info` 实算并升级 ABI 版本**。`gpu_abi.h` 方法集需按 iOS 18.7.8 是否用 `GpuMethodWindow`/稀疏 Bind/共享事件裁剪 |

### 3.2 A6XX 硬件事实与调度前提

- **单硬件环**：A6XX 只有一组 `CP_RB_BASE/CP_RB_CNTL/CP_RB_RPTR_WR/CP_RB_RPTR_ADDR/CP_RB_RPTR/CP_RB_WPTR`（Mesa pin `4104022` 的 `a6xx.xml:147-153`），没有 `CP_RB1_*`。
- **存在 context-switch 寄存器**：`CP_CONTEXT_SWITCH_CNTL`(0x08a0)、`CP_CONTEXT_SWITCH_SMMU_INFO`(0x08a1)、`PRIV_NON_SECURE_RESTORE_ADDR`(0x08a3)、`PRIV_SECURE_RESTORE_ADDR`(0x08a5)、`NON_PRIV_RESTORE_ADDR`(0x08a7) 等 `variants="A6XX-A7XX"`（`a6xx.xml:320-326`）；`PC_CONTEXT_SWITCH_GFX_PREEMPTION_MODE` 0x9e72（`a6xx.xml:3556`）。硬件寄存器存在 ≠ 默认启用。
- **Linux v6.12（本仓 `pins/linux-reference.toml` mainline pin，commit `adc218676eef25575469234709c2d87185ca223a`）**：`drivers/gpu/drm/msm/adreno/a6xx_gpu.c:2305` 调 `adreno_gpu_init(..., &funcs, 1)`（1 ring）；v6.12 无 a6xx preemption 实现；`msm_gpu.h:462` 注释“generations without preemption (nr_rings==1)”。
- **Linux master（非 pin，仅对照）**：`a6xx_preempt.c` 存在但 `gpu->nr_rings == 1` 直接返回；`enable_preemption` 默认 -1 且模块说明“A7xx+ only”或需要 `ADRENO_QUIRK_PREEMPTION`（`a6xx_gpu_master.c:2797-2800`）；master `a6xx_catalog.c` 的 a640 条目 (`revn=640`, `family=ADRENO_6XX_GEN2`, `a6xx_catalog_master.c:1029-1050`) quirks 仅 `HAS_CACHED_COHERENT | 4GB_VA`，**没有 `PREEMPTION`**。
- **raphael 下游 kernel 线索（`pins/linux-reference.toml` raphael-dts，LineageOS sm8150 commit `59220a048d04516e7fe1dfc094507930166a1e60`，仅供后续真机取证）**：`drivers/gpu/msm/adreno-gpulist.h:418-438` 的 `ADRENO_REV_A640` `patchid=0` features **不含** `ADRENO_PREEMPTION`；`:440-460` 的 `A640` `patchid=ANY_ID` 才含 `ADRENO_PREEMPTION | ADRENO_ACD | ADRENO_LM`。`adreno_ringbuffer.c:385-404` 仅当 `ADRENO_FEATURE(ADRENO_PREEMPTION)` 时 `num_ringbuffers = gpudev->num_prio_levels`（a6xx 为 `KGSL_PRIORITY_MAX_RB_LEVELS=4`，`kgsl.h`），否则为 1。
- **结论/待取证**：raphael 实机是哪种 a640 revision/patchid、是否启用 preemption，必须真机只读取 GPU 版本/feature（后续正式 M3 任务，不得直接写 `board.toml`）。在取证前默认按 **1 环无中途抢占** 设计，不能把 TurnipMetal 默认 4 环抢占契约当作 a640 既有能力。

### 3.3 单环 + job 边界优先级裁剪清单（已在主机原型验证，不与 `M3` 真机混同）

前序本机 `/tmp/opencode/` 临时原型（不入库）在 TurnipMetal `c84ebbe` 上实测：
- 上游原测试：`gpu-device`（34 函数/256 CHECK）+ `sparse-memory`（9 函数/76 CHECK）+ `page-tables` 全过（gcc 13.3 / clang 18.1.3，ASan+UBSan，10/10 稳定）。
- a6xx 三模型：模型 1（单环 FIFO 无抢占，对齐 Linux v6.12）`gpu-device` 13 处 CHECK 失败于 `promises/fairness/desktop/awaited/across/endless`；模型 2（4 环仅 job 边界切换）11 处失败于 `fairness/desktop/awaited/across/endless`；模型 3（4 环 IB 边界中途抢占对照）全过；`sparse-memory` 三模型全过。
- 单环裁剪原型改动：**5 个内核文件**——`kernel/GpuHardware.h`（`GpuRings` `Count=1`，移除 `Desktop/current/enter/used/switches`，新增 `progress()`；22 行 diff）、`kernel/GpuTimeline.h`（去 `promised`/`forget`；2 行）、`kernel/GpuScheduler.h`（单 Lane、`RingDepth=1`、`ready/sooner/quiet`；41 行）、`kernel/GpuScheduler.cpp`（重写选择/完成/`tick`/`rewind`；135 行）、`kernel/GpuDevice.cpp`（`describe` 去掉 `ring switches` 1 行）。**无需改**：`GpuDevice.h`（建议改 `used` 注释）、`GpuResidency`/`GpuMemory`/`GpuSpace`/`ArmSmmu4K`/`GpuCache`/`GpuSurfaceCache`/`GpuUserClient`/`GpuWindows`、`gpu_abi.h`。
- 单环调度语义：`RingDepth=1`（job 运行完才在软件队选择下一个，保证边界优先级有效）；ready 只看队列前驱 `reached()` 与事件 wait `reached()`（删除 `promised[]`）；顺序=render-server 优先 → `owner->used` 最小程序 → 队列 `served` 轮转 → 到达顺序；`tick()` 使用 `rings_->progress()` 连续无进展判定（`progress()` 语义来自 Linux v6.12 `a6xx_progress()` `a6xx_gpu.c:2082-2113` 对 `CP_IB1/2_BASE`、`CP_IB1/2_REM_SIZE`、`CP_ROQ_AVAIL_IB1/2` 的状态比较，及 `msm_gpu.c:498-528` `made_progress` 重试思想）；恢复时单环仅可能有 1 个在飞 job，`Replay.others/siblings` 基本恒 0。
- 测试适配（单环原型中实际修改）：`tests/kernel/gpu-device.cpp` **12 个函数**（`order`、`surfaceOrder`、`fairness`、`desktop`、`awaited`、`across`、`recoveryOfQueues`、`skippedWriter`、`recoveryLimits`、`recovery`、`recoveryOfBoth`、`endless`，约 109 行 diff）+ `tests/kernel/sparse-memory.cpp` 1 处（`order` 的 `onRing()==2→1`，2 行）；`tests/kernel/fake/GpuMachine.h` 必须按新 `GpuRings` 接口重写（旧 fake 仍按 4 环 `enter/used/switches/current` 实现）。替换为本任务级别的 a640 单环模型后，适配测试 10/10 稳定通过。
- **两项需后续实证的调度取舍**（本次只作为设计决策保留，不写入硬件常量）：
  1. 公平指标：原 `GpuRings::used/enter` 依赖驱动按环累计时间；单环原型改用 core 在 `finish` 中按 `GpuNow() - busy_since` 累加 `owner->used`。墙钟受调度/中断抖动影响，正式实现建议评估用 GPU 通道计数器/CP 时间戳（需与 `GpuDevice::setClock` 的 19.2MHz 时基契约统一）。
  2. 挂死阈值：原型用“连续 2 次 `progress()` 为假”且从新 job 第一次探测可能先看到状态变化（测试用 `ticks(3)` 覆盖）；Linux master `made_progress` 有 `DRM_MSM_HANGCHECK_PROGRESS_RETRIES` 与 hangcheck 周期；单条超长 compute IB 期间 `a6xx_progress` 可能看似无变化，重试次数/周期必须在正式任务按源码+真机/模型证据确定并写入常量来源。

### 3.4 若真机确认 a640 抢占可用（备选）

需要：4 个 ring 的硬件编程（`CP_RB_BASE..` 上下文切换、每环 preempt record/restore addr、`CP_CONTEXT_SWITCH_SMMU_INFO`、postamble、GMEM save/restore 使能、keepalive、IRQ 中完成切换、挂死恢复）参照 master `a6xx_preempt.c` 与下游 KGSL `adreno_a6xx_preempt.c`；并验证 a640 是否支持 `preempt_level`/`uses_gmem`/`skip_save_restore` 组合。此时 TurnipMetal 4 环 `GpuRings` + `GpuScheduler` 契约可保留，单环裁剪不启用；本预研未实现该路径，故状态为 open。

---

## 4. 用户态构建与 ABI 差距清单

### 4.1 TurnipMetal 构建链 vs 本仓 `userland/build_framework.py`

| 需求 | TurnipMetal 做法（引用） | 本仓现状/差距 |
|---|---|---|
| Mesa Turnip/ir3 静态库 | `tools/metal_backend.py:3-9,31-34,178`：Meson 交叉编译 pin Mesa `4104022…` + `mesa/series` 63 补丁；`GENERATION = '<A8XX>'` 只实例化 `<A8XX>` 模板；产出 `driver/libadreno.a`、`compiler/libturnip.a` | `pins/gpu-userland.toml` pin `mesa-24.3.0`，无 Meson 构建入口；`userland/build_framework.py:55` `TARGET_KINDS = {"executable":2,"dylib":6}` 仅直接 clang 编可执行/dylib，不支持 Meson/静态库/patch series |
| 编译器插件 | `tools/metal_compiler.py:3-8,64-66`：编 LLVM 21.1.8 BitReader 等静态库，链接 `libMetalCompiler.dylib`，`-exported_symbol '_MTLCompiler*'`，输出 `@rpath/libMetalCompiler.dylib` | 无对应 target kind/CI job；LLVM 19.1.0 工具链 pin（`pins/gpu-userland.toml:29-50`）与 21.1.8 不一致 |
| `.bundle` 打包 | `tools/metal_driver.py:20,23,26,60-62,74-77,80-92`：`-target arm64e-apple-macos26.0`、`-bundle`、自造 `IOGPU.tbd` 链接 `IOGPU.framework`/Metal/IOSurface/IOKit；`assemble` 产出含 `libAdrenoCompiler.dylib` 与 `compiler.identity`（sha256(plugin+shader_abi.h)）的 bundle | 无 GPU `.bundle` 目标类型/签名/Info.plist 流程；iOS 18.7.8 target 应为 `arm64e-apple-ios18.0` 且不能链 macOS `IOGPU.tbd` 假设（仍需 SPI 取证） |
| 签名/部署 | `tools/metal_driver.py` 末尾签名 + 手机安装策略在外部 | 本仓规则：所有可执行/dylib `ldid -Cadhoc` + 正确 entitlements；rootfs 改动只能走 `runtime/overlay.toml`（`AGENTS.md` §6）；GPU `.bundle` 安装策略需正式 `runtime` 任务声明与回滚 |

### 4.2 `shader_abi.h` / a6xx 寄存器与 iOS SPI 差距（逐项引用）

- `shader_abi.h:15` `chipID = 0x44050001`（注释明确 SM8750 Adreno 830）；`:16` `ucheTrapBase = 0x1fffffffff000`；`:21` `bitcodeVersion = 32023`；`:22` `serviceFlags = 1<<3|1<<4|1<<8`；`:25` `openGLServiceFlags = serviceFlags | 1<<5`。这些是 macOS 26/27/Metal 编译服务契约，iOS 18.7.8 需重新取证（见 §5.4）。`backend/kernel.cc:12-13` 与 `compiler/plugin.cpp:26` 都会比对 `chipID`；a640 的 `chipID` 必须从真机/ADIP/Linux 源取得，不能沿用 A830。`ucheTrapBase` 对 a640 是否相同未知。
- **手写 PM4/寄存器包在 A6XX 上寄存器地址不成立**（以 TurnipMetal 自己 pin 的 Mesa `4104022` 的 `src/freedreno/registers/adreno/a6xx.xml` 核对）：
  - `shader_abi.h` 的 compute NDRANGE 使用 `SP_CS_NDRANGE = 0xa9d4`、`SP_CS_NDRANGE_7 = 0xa9df`（`shader_abi.h` 内 `Commands`/`DispatchCommand` 段）；但 `0xa9d4..0xa9df` 在 `a6xx.xml:4767-4783`（A6XX 的 `SP_CS_NDRANGE_0..6`）是 **`0xb990..0xb996`**，而 `0xa9d4` 等是 `variants="A7XX-"`（`a6xx.xml:4813-4865`），且 A6XX 无 `SP_CS_NDRANGE_7` 的 A7XX- 版本可用。
  - `shader_abi.h` 的 push constant 寄存器 `SP_SHARED_CONSTANT_GFX = 0xab30` 在 `a6xx.xml:4989-4990` 中 `0xab40` 为 `A7XX`、`0xab30` 为 **`A8XX-`**；A6XX 对应的是 `HLSQ_SHARED_CONSTS`（`a6xx.xml:4992`，offset `0xbb11`，`variants="A6XX"`）。`SP_PS_CONST_CONFIG` 也呈 A6XX=`0xbb10` vs A7XX-=`0xab03`（`a6xx.xml:4986-4987`）。
  - 因此 a640 的 `backend` 不能照抄 `shader_abi.h` 中的 `Commands/DrawCommand/DispatchCommand/PatchCommand/KernelPipeline` 裸包生成逻辑；应改为用 Mesa freedreno 的 a6xx 代际代码（Turnip `<A6XX>`）或自研按 `a6xx.xml` 生成的包，且本预研未验证任何 a6xx 命令流在真机的正确性。
- `driver/MetalSPI.h:2` 明确写“the `_MTL*` classes it derives from, macOS 27.3”，并声明 `MTL4CommandQueueSPI`/`MTL4CommandBufferSPI`/`MTL4CompilerSPI`/`MTL4RenderCommandEncoderSPI`/`MTL4ArgumentTableSPI`/`MTLTensorSPI` 等（`MetalSPI.h:38-40` 等）；`driver/metal4/` 存在 20 个文件。iOS 18.7.8 静态预检无这些公共 Metal 4 协议（`§5.3`），故 iOS 18.7.8 `driver` 必须面向 Metal 3 时代 SPI 重新裁剪，不能直接编译 macOS `driver/`。
- `driver/Plugin.mm:10-11,28` 定义 `@interface TurnipMetalDevice : IOGPUMetalDevice` + `initWithAcceleratorPort:(io_service_t)`，并链接 macOS `IOGPU.framework`（`tools/metal_driver.py:26-33`）；而 iOS 18.7.8 预检发现 `-[IOGPUMetalDevice initWithAcceleratorPort:options:]` 是双参 selector，`-[_MTLDevice initWithAcceleratorPort:]`/`-[MTLIOAccelDevice initWithAcceleratorPort:]` 为单参（`§5.2`）；需要按 iOS 18.7.8 的类/加载机制重定入口与继承关系。
- **可借鉴的设计**：（1）`gpu_abi.h` 的版本化 ABI（`GpuAbiVersion=2`、`GpuOpenType = 0x41330000|version`）与 `GpuMethodInfo` 能力查询；（2）`shader_abi.h` 作为 driver 与编译器插件唯一共享布局，其摘要参与系统着色器缓存身份（`tools/metal_driver.py:74-77`），可防止 ABI 漂移；（3）`GpuHardware.h` 把硬件驱动收敛到 `GpuRings/GpuWalker/GpuPower` 三个接口、核心可在 `GPU_HOST_TEST` 下编译的做法；（4）`backend/kernel.cc` 与 `compiler/plugin.cpp` 的 chip 校验与版本拒绝。

### 4.3 本仓 `userland/gpu` `.bundle`/构建链建议

- 新增专用 GPU 用户态构建入口（例如 `userland/gpu/build.py` 或 `tools/build` 子命令），而不是扩展 `build_framework.py` 的 `executable`/`dylib` 语义去硬塞 Meson；输入：gitignored `inputs/userland/iPhoneOS.sdk`（显式本地模式）或 macOS CI `--xcode-sdk`（`userland/TOOLCHAIN.md` 方案 B），输出确定性 manifest（源码 commit、Mesa/LLVM patch 状态、SDK 版本、每个二进制 sha256）与签名（`ldid -Cadhoc` + entitlements）。
- 若走 B2（引入 TurnipMetal backend/compiler）：构建需要 Meson/ninja/交叉文件/LLVM 21.1.8 静态库、`-bundle` + Info.plist + 内嵌 `libMetalCompiler.dylib` 与 `compiler.identity`；注意其 `tools/Dockerfile` 是 GPL-2.0-only，构建环境需重写/隔离，不把其 GPL 文件放入本仓代码。
- `.bundle` 安装/注入只通过 `runtime/overlay.toml` 的 `file-replace`/`plist-edit`/`service-policy` 等声明，保留备份/回滚（`AGENTS.md` §6）；在真机确认前不得进入 `daily` 根镜像/默认持久路径。

---

## 5. 本地 iOS 18.7.8 `Metal.framework` / 编译服务契约只读预检

### 5.1 方法、输入与边界

- 输入：本机 gitignored T-M2-18 产出的 iOS 18.7.8 (iPhone11,8, 22H352) rootfs 基础镜像 `artifacts/rootfs/0.1.0/rootfs-base-0.1.0.img`（由私有 IPSW `iPhone11,8_18.7.8_22H352_Restore.ipsw` 8,683,785,175 B、sha256 前缀 `aa6426a4…` 构建，见 `调试记录/2026-12-29-tm2-18-rootfs/`）。
- 操作：在主机用 `7z` 只读列出/提取该 HFS+ 镜像中 `System/Library/Frameworks/Metal.framework`、`IOGPU.framework`、`MTLCompiler.framework` 与 `private/preboot/Cryptexes/OS/System/Library/Caches/com.apple.dyld/dyld_shared_cache_arm64e*`（69 个文件，合计 5,122,335,914 B）到系统临时目录；检查 `Info.plist`、Mach-O 类型、字符串与符号名，随后清理临时文件。**未重建 rootfs、未运行任何 Apple 二进制、未接触真机、未联网**。
- 注意：rootfs 基础镜像经 T-M2-18 PAC 改写/ldid 重签（针对 Mach-O 文件），本次读取的 dyld 共享缓存与静态符号/Info.plist 内容未执行；结论是**静态存在性/字符串证据**，不等价于运行时 ABI 或真机加载验证（§5.5）。

### 5.2 驱动加载/类清单预检结果（问题①）

- 根fs 文件与 plist：
  - `System/Library/Frameworks/Metal.framework/Info.plist`：`CFBundleIdentifier=com.apple.Metal`，`CFBundleExecutable=Metal`，`CFBundleShortVersionString=368.51`，`DTPlatformVersion=18.7`，`MinimumOSVersion=18.7`（sha256 `8715a849789b0fca0e6ba0e73d33fcaae6831c60fe42bf4e31bd1e5c7f74eb1e`）；其二进制在 dyld 共享缓存中（缓存内路径字符串 `/System/Library/Frameworks/Metal.framework/Metal` 出现 230 次）。
  - `System/Library/PrivateFrameworks/IOGPU.framework/Info.plist`：version `104.6.3`，`DTPlatformVersion=18.7.3`（sha256 `ca9a4e19b169e22fa98a9b2fc9db578f8ec495f6dad9ee520fa8b4eabcfa6ea0`）；缓存路径 `/System/Library/PrivateFrameworks/IOGPU.framework/IOGPU` 出现 45 次。
  - `MTLCompiler.framework/Versions/32023` 与 `Versions/32024` 均存在；两者 `Info.plist` 相同（sha256 `3a1bf2cb845b6f75565fb57cef8ca105b95403c441b7d831677e1b31c0415538`）：`CFBundleIdentifier=com.apple.MTLCompiler`、`CFBundleShortVersionString=368.51`、`DTPlatformVersion=18.7`、`DTCompiler=com.apple.compilers.llvm.clang.1_0`；各有 `libmetal_boundscheck.a` 资源，主二进制在共享缓存中。
- 共享缓存符号/字符串（`dyld_shared_cache_arm64e.symbols` 870,563,840 B sha256 `f1077bf5cacd4a5f4c0df055f57853bf1d4e6314c23a49a06cc45aa71f180dd7`；关键子缓存 `.01` 87,490,560 B sha256 `108e00fc1482089ab6d4a5b68492cdb062253983df2c328059a348fbdc793cf7`、`.42` 115,097,600 B sha256 `8d55c3620f55c3c40f5e702e701bff2c87e77dd4ec5bbb7894a42ff046ba2692`、`.58` 115,032,064 B sha256 `1803229b1f16fb28b94f57ea593afb7b73a1744aa9dfb0fb713641b7eb254f60`、`.37.dyldlinkedit` 187,203,584 B sha256 `380222f3cab1ed501f7189effcf7f399abd48be35707dd709ccb87fb72cd5012`、`.66.dyldlinkedit` 331,776,000 B sha256 `fd1b355b2ad2500a9ad6a4b58dab68b336069df787b9b9b13b437ada389796c0`）：
  - **属性/服务字符串**：`MetalPluginName`（缓存总 11 次，含 `.01`、`.42`）、`MetalPluginClassName`（2 次，在 `.01`/`.42`）。在 `Metal.framework` 附近字符串连续出现 `MetalPluginName`、`/System/Library/Extensions`、`.bundle`、`MetalPluginClassName`、`%s: IOMainPort failed %x.`、`-[MTLIOAccelServiceGlobalContext init]`、`IOAcceleratorES`（`IOAcceleratorES` 缓存总 12 次）、`%s: IOServiceGetMatchingServices failed %x.`；`.42` 同段还出现 `IOGPUMetalDevice`、`-[IOGPUMetalDevice initWithAcceleratorPort:options:]`、`DISABLE_GPUIO`。
  - **类与 selector**：共享缓存含 `_MTLDevice`（1184 次）、`MTLIOAccelDevice`（168 次）、`IOGPUMetalDevice`（223 次）；`initWithAcceleratorPort`（42 次）具体 selector 包括 `-[_MTLDevice initWithAcceleratorPort:]`、`-[MTLIOAccelDevice initWithAcceleratorPort:]`、`-[IOGPUMetalDevice initWithAcceleratorPort:options:]`（双参数）、`-[MTLIOAccelServiceDescriptor initWithAcceleratorPort:deviceClass:]`、`+[IOGPUMetalDevice registerService:]`。符号 `getMetalPluginClassForService`（1 次）、`MTLIOAccelServiceGlobalContext`（13 次）、`MTLIOAccelServiceDescriptor`（13 次）；未找到 `registerAcceleratorService`。
  - `NSPrincipalClass` 在共享缓存出现 17 次（通用 plist 键，非 Metal 专有证据）。
  - **初步判断**：iOS 18.7.8 的 Metal 驱动插件加载机制证据指向 `IOAcceleratorES` 加速器服务 + IOKit 属性 `MetalPluginName`/`MetalPluginClassName` + `/System/Library/Extensions/...bundle`（与 macOS IOGPU 的 bundle 加载思路相近，但入口类/初始化 selector 不同：iOS 的 `IOGPUMetalDevice` 为双参 `initWithAcceleratorPort:options:`，`_MTLDevice`/`MTLIOAccelDevice` 为单参）；`hackios-raphael` 的 `SweetMetal2.mm`/`Info.plist` 使用 `_MTLDevice` 子类 + `NSPrincipalClass` 仅为线索，不可直接当作 iOS 18.7.8 结论。
  - **遗留**：静态字符串/符号不能确定 `getMetalPluginClassForService` 实际读取的 IOKit 属性、bundle 路径/后缀规则、所需 entitlements、类实例化流程；需后续 SPI 取证任务（对 `Metal.framework` 缓存映像做受控反汇编/或真机最小探针，不提交 Apple 二进制）。

### 5.3 Metal 4 预检结果（问题②）

- 在提取的 69 个 dyld 缓存文件（4.77 GiB）中运行全量字节计数：`MTL4CommandQueue`、`MTL4CommandBuffer`、`MTL4Compiler`、`MTL4CommandAllocator`、`MTL4RenderCommandEncoder`、`MTL4ComputeCommandEncoder`、`MTL4ArgumentTable`、`MTLTensor` 均为 **0 次**。
- 仅有 44 处 `MTL4` 字节串，实为不相关内部命名（如 `GPUTools3::MTL4...AsString` 调试格式化符号、`MTL4Size`/`MTL4Heap` 内部类型），不是公共 Metal 4 类/协议。
- **结论**：iOS 18.7.8 无公共 Metal 4 API；TurnipMetal `driver/metal4/`（20 文件）与 `MetalSPI.h` 中 `MTL4*`/`MTLTensorSPI` 声明及 macOS 26/27 的 `bitcodeVersion=32023`/`serviceFlags` 需按 iOS 18.7.8（Metal 3 时代）重新设计，不能作为 ABI 事实沿用。

### 5.4 编译服务插件入口（问题③）

- **`MTLCompilerService.xpc/MTLCompilerService`**（根fs 独立 Mach-O arm64e PAC00 executable，66,672 B，sha256 `d2cc8fcb7b6ca06cfd1f1af11cdab588b574846d4b07fd8675355f70289926c5`）字符串显示：
  - 它 dlopen `/System/Library/PrivateFrameworks/MTLCompiler.framework/Versions/32023/MTLCompiler` 与 `.../32024/MTLCompiler`（`Failed to dlopen MTLCompiler framework with error: %s`、`Could not load compiler plugin at %s`、`pluginPath`）；说明 iOS 18.7.8 存在两个 MTLCompiler ABI 版本目录 `32023` 与 `32024`。
- **导出的 `_MTLCompiler*` 入口符号**（在 `.37.dyldlinkedit`/`.66.dyldlinkedit`/`.58` 缓存映像中匹配）：
  `_MTLCompilerCreate`、`_MTLCompilerDelete`、`_MTLCompilerBuildRequest`、`_MTLCompilerBuildRequestWithOptions`、`_MTLCompilerBuildRequestWithSerializedBitcode`、`_MTLCompilerReleaseReply`。
- **字符串证据**（`.58` 同一字符串段）：`simulatorDummyPlugin`、`/System/Library/Extensions/`、`/System/Library/PrivateFrameworks/`、`.framework`、`.bundle`、上述入口名列表、`Driver does not support MTLCompilerBuildRequestWithSerializedBitcode, but MTLCompilerOptionCompilerPluginRequiresSerializedBitcode was set.`、`Invalid serialized bitcode.`。`.symbols` 中有 `MTLCompilerPluginInterface::init(char const*, void const*, unsigned)`、`MTLCompilerPluginInterface::compilerBuildRequest(...)`、`MTLCompilerConnectionManagerPrivate::registerCompilerPlugin(char const*, dispatch_data_t)`、`MTLCompiler initWithTargetData:cacheUUID:pluginPath:device:compilerFlags:` 等方法符号，以及 `validPathPrefixes`/`validPluginSuffixes` 静态局部符号。
- **与 TurnipMetal `compiler/plugin.cpp` 的对应关系**：
  - TurnipMetal 导出的 4 个 C 入口（`compiler/plugin.cpp:22` `MTLCompilerCreate`、`:31` `MTLCompilerDelete`、`:33` `MTLCompilerBuildRequestWithSerializedBitcode`、`:62` `MTLCompilerReleaseReply`）与 iOS 18.7.8 缓存中 6 个 `_MTLCompiler*` 符号中的 4 个**名称完全对应**；另外 iOS 还导出 `MTLCompilerBuildRequest` 与 `MTLCompilerBuildRequestWithOptions`（TurnipMetal 未提供）。
  - `shader_abi.h:21` `bitcodeVersion = 32023` 与 iOS 18.7.8 `MTLCompiler.framework/Versions/32023` 目录一致；但同时存在 `Versions/32024`，需后续验证 iOS 18.7.8 默认/按请求选择哪个版本目录，以及 TurnipMetal 仅面向 32023 的 AIR/metadata 解析是否兼容 32024。
  - **尚未验证**：上述 C 入口的参数/返回值 ABI、`CompileKey`/`BSD`/统计结构布局、序列化 bitcode bit 位（`shader_abi.h:21-25`）、`serviceFlags`/`openGLServiceFlags` 位含义（macOS 26/27 契约）、`chipID` 校验与 `ucheTrapBase`（`shader_abi.h:15-16`）在 iOS 18.7.8 与 a640 上的值、`MTLCompilerPluginInterface` 对插件路径后缀/前缀的实际约束与 entitlements。这些列为后续 SPI 取证与真机验证 open items，禁止直接从 macOS 版本推断。

### 5.5 预检 open items（需后续任务）

1. 对 `Metal.framework`/`IOGPU.framework`/`MTLCompiler` 的 iOS 18.7.8 缓存映像做受控反汇编或最小真机探针，确认：`getMetalPluginClassForService` 使用的 IOKit 属性与 bundle 路径规范、bundle 所需类/selector（单参 vs `initWithAcceleratorPort:options:`）、entitlements/AMFI 要求。
2. 确认 `MTLCompiler` 插件入口精确函数签名/结构体布局，以及 `Versions/32023` vs `32024` 的选择条件和 AIR bitcode 版本/flags 对应关系。
3. 确认 raphael 真机 GPU revision/patchid 与 preemption 能力（见 §3.2）。
4. 确认 raphael XNU 的页大小/缓存维护接口与 IOSurface.kext 符号表是否匹配 TurnipMetal `GpuCache.cpp`/`GpuSurfaceCache.cpp` 假设（§3.1）。

---

## 6. 本任务主机契约模型（已落库）

为在不引入真机/Apple 头文件/第三方源码的前提下固定“单环 + job 边界优先级”契约，新增：
- `tests/gpu_pre/include/single_ring_gpu_core.h`
- `tests/gpu_pre/src/single_ring_gpu_core.cpp`
- `tests/gpu_pre/tests/test_single_ring_core.cpp`
- `tests/gpu_pre/README.md`
- `tests/test_gpu_pre_research.py`（接入 `tests/` 自动发现与 `./tools/check` 测试数对账）

模型覆盖（127 个 C++ 检查）：Config/JobDesc 版本+长度握手、容量/工作单元/wait/signal 数量与 stale 句柄拒绝、失败提交不破坏状态（含重复 init/close/destroy/release 拒绝）、队列 FIFO 与同队列前驱 `reached` 门禁（前序未退休时无事件 wait 的后序 job 不得越过上环）、事件 wait/signal 与事件不回退、job 边界 render-server 优先且运行中 job 不被中途抢占、最少服务程序公平与同程序队列轮转（`served_seq` 优先于 `arrival`）、可注入 `ProgressProbe` 与 `hang_ticks` 单次 `ring_failed` 通知、`recover(blame)` 对未归责 job 重放/`stood` 二次恢复/已关闭程序 job 跳过且仍投递 signal 与 fault 序号、事件引用计数与清理、确定性 trace 重复一致。`tests/test_gpu_pre_research.py` 另做 6 个源码 mutation（`desktop_priority_removed`、`event_wait_removed`、`queue_predecessor_reached_removed`、`queue_round_robin_removed`、`hang_threshold_removed`、`closed_program_skip_removed`）并断言编译成功且测试以对应 `FAIL <check_name>` 非零退出，证明测试能抓到这些缺陷（其中 `queue_predecessor_reached_removed` 与 `queue_round_robin_removed` 对应的两项漏检由主控验收独立 mutation 抽查发现，已在验收 review-fix 提交中补齐测试与 mutation）。模型所有阈值/上限均由 fixture 显式传入，不是硬件事实。

---

## 7. 后续 M3 拆卡建议（顺序与 Gate 前置）

> 不新建仓库；继续用 `tools/worktree` 特性分支并行。下列均为建议，由主控/用户决定任务 ID 与是否建卡。现有门禁注意：`kernel/module_contract.py:362-371` 要求 `module.json` 的 `subsystem` 存在 `kernel/subsystems/<name>/manifest.toml`；`tests/test_tasks_board.py` 目前精确断言 `kernel/subsystems/` 为 **7 个** manifest；`kernel/ci_modules.py:130` 对 `modules.toml` 取所有 profile 并集编译并链入共享 `kernel.macho`（模块级 profile 隔离尚未实现）。

| 顺序 | 建议任务 | 前置/依赖 | 范围/输出 | 验证/Gate |
|---|---|---|---|---|
| 0 | **ADR-0004 / `pins/gpu-userland.toml` 路线决策与 pin 修订**（主控/用户） | 本报告 §2 提案；用户确认 A/B1/B2 | 修订 ADR-0004 文案（如选 B1/B2）、增加 TurnipMetal commit/许可 pin；决定 Mesa/LLVM 条目是否分拆；不改 `daily` | 只文档/配置；`./tools/check` + `tools/tasks validate`；不声称 M3 Gate |
| 1 | **iOS 18.7.8 Metal SPI / 编译服务 ABI 取证**（主机或 RAM 探针受限） | 无真机前提（主机反汇编用本机 IPSW 私有输入）；结果回填新 SPI 头/文档 | 产出 iOS 18.7.8 `MetalSPI` 契约（加载属性/selector、`_MTL*` 基类、`MTLCompiler*` 入口签名/结构、`bitcodeVersion`/`serviceFlags`、抢占? no）；明确 `driver`/`compiler` 可复用/必须重写清单 | 主机测试/契约文档；若需真机则归 M1/M2 Gate 后 RAM 任务；不得提交 Apple 二进制 |
| 2 | **GPU 内核核心模块（单环调度 + 可移植内存核心）** | 任务 0 决策、任务 1 的 ABI 头（`gpu_abi`/`shader_abi` 本地版本）；需主控新增 `kernel/subsystems/gpu/manifest.toml`（同步更新 `tests/test_tasks_board.py` 的 7→8 manifest 断言） | 若走 B1 引入/重写 `GpuMemory`/`GpuResidency`/`GpuSpace`/`ArmSmmu4K` 可移植核心 + 单环 `GpuScheduler`（`RingDepth=1`、`progress()`、无空 job 探针）；按 `drivers/README.md` 拆 `module.json`/exports/tests，**先不进 `boards/raphael/modules.toml`**；修正 `GpuClockTicks/Ns`、`GpuPageBytes`、`GpuSpace` 4GiB/对齐/页表约束等平台假设（以 Linux/DTS/真机证据为准） | `./tools/build drivers`、`./tools/check`、主机 tests/mutation；特性分支可临时启用模块跑 `kernel.yml` 验证链接，合并前撤回或待 `ci_modules` profile 隔离任务 |
| 3 | **a640 硬件驱动与 preemption 取证/实现** | 任务 2 契约；设备恢复/用户授权；M1 Gate 未过时仅主机预研 + 只读记录 | 真机只读取 GPU revision/patchid/preemption feature；按 Linux v6.12+下游 KGSL 资料实现 GMU/HFI/zap/CP/SMMU/clock/power/firmware；选择单环（无抢占）或实现 a6xx preempt（4 环）；先 `fastboot boot` RAM-only 经 `tools/device` | 真机 RAM 冒烟证据（L5）；不持久写闪存；任何持久写需用户确认+回退（L6）；M1/M2 Gate 前置 |
| 4 | **GPU 用户态构建链（`.bundle` + 源码构建）** | 任务 0/1；`userland/TOOLCHAIN.md` 方案 B | `userland/gpu/` 专用构建脚本/CI（Meson/pin Mesa 子集或自研 backend、LLVM BitReader、`.bundle`/`libMetalCompiler.dylib`/Info.plist、`ldid -Cadhoc`、manifest 哈希）；若走 B2 需分拆 LLVM pin；不引入预编译二进制/GPL 构建文件 | macOS CI 构建产物 + host 校验；不冒充真机通过 |
| 5 | **用户态 driver/backend/compiler 分层任务** | 任务 1 SPI 头、任务 4 构建链；按任务 0 路线 | 先 backend 纯命令流/AIR 解析主机测试（引用 `a6xx.xml` 与 `mesa-24.3.0`/或授权新 pin）；再 iOS 18.7.8 Metal SPI driver；再 compiler 插件；每层带 host tests/mutation；`runtime/overlay.toml` 安装策略单独立项 | 主机测试 + macOS CI；真机 L5 RAM 后逐层；不报高 Apple family 直到 shared events 链路验证 |
| 6 | **runtime overlay 安装/回滚 + 真机 GPU 冒烟** | 任务 3/5；M1/M2 Gate、用户确认 | `runtime/overlay.toml` 声明 `.bundle`/随附 dylib 安装、校验、回滚；`tools/device` RAM-only 冒烟采集 GPU 计数/日志/摄像头证据；不建新仓 | L5（RAM）→ L6（持久需显式确认+回退）；按 `docs/ARCHITECTURE.md` Gate 口径 |

同时建议补一张**工程小卡**：让 `kernel/ci_modules.py` 支持按 profile 选择启用模块/把候选模块单独链接而不进默认 `kernel.macho`（当前取并集，`module_contract.py:131` `enabled_module_specs(root)` 无 profile 参数时合并所有 profile），否则 GPU 模块在真机/CI 验证前无法既保留 host tests 又避免污染默认内核镜像。

---

## 8. 证据与复现（本机归档，脱敏）

证据目录：`调试记录/2026-12-31-gpu-pre-research/`
- `README.md` / `结论.md` / `evidence.json`：本任务执行摘要与机器可读结果。
- `commands.txt`：脱敏命令（上游快照、主机测试、iOS 18.7.8 只读提取/计数/哈希、模型编译与 mutation）。
- `logs/`：`tests/test_gpu_pre_research.py` 输出、6 个注册 mutation 失败输出、C++ 正常测试输出、`acceptance_review.log`（主控验收独立 mutation 抽查与 ASan/UBSan 复核）、iOS 18.7.8 预检摘要（仅哈希/计数/布尔与 Info.plist 版本，无 Apple 二进制/完整 strings/序列号）。
- 关键复现命令：
  ```sh
  python3 -m unittest -v tests.test_gpu_pre_research
  c++ -std=c++17 -Wall -Wextra -Werror -O2 -Itests/gpu_pre/include \
    tests/gpu_pre/src/single_ring_gpu_core.cpp tests/gpu_pre/tests/test_single_ring_core.cpp -o /tmp/gpu_pre_core && /tmp/gpu_pre_core
  ```
- 上游快照主机实验结果（来自本机临时只读快照，不入库）：`python3 tools/test kernel page-tables` 通过；`gpu-device`/`sparse-memory` 在 gcc 13.3 与 clang 18.1.3 下通过；三模型与单环裁剪结果见 §3.3。正式实施前应把采用的模型/原型命令固化进正式任务卡，不依赖临时目录。

### 未测/遗留总表

- 未接触真机/不写闪存；未验证 raphael GPU revision、preemption、SMMU、GMU/HFI/zap、GPU 真机启动与性能。
- iOS 18.7.8 静态预检只覆盖符号/字符串/Info.plist 存在性，未做反汇编函数签名确认、未运行 Apple 二进制、未真机验证插件加载/entitlements/AMFI。
- 未实现 a640 backend/compiler、`.bundle` 构建链、kernel `gpu` 模块/manifest/`module.json` 或 runtime overlay；未改 ADR/pins。
- TurnipMetal 上游 HEAD `13d1782`、onepluspad HEAD `f54fbf6` 与 AetherMetal HEAD `02e1f93` 未做差异复核；正式 pin 前需重新审查。
