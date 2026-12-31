# ADR-0004: GPU 采用 TurnipMetal 式架构（B1：自研主线 + 按许可引入核心）

- 状态：已采纳（2026-12-28 用户决定自研 TurnipMetal 式；2026-12-31 用户决定修订为 B1）
- 对应：`docs/ARCHITECTURE.md` §12 ADR-0004

## 背景

原讨论选项为 Mesa freedreno + 薄 Metal 兼容层、或参考 `onepluspad-2pro-macos` 自研完整 Metal 驱动（TurnipMetal 式）。用户最初选择自研 TurnipMetal 式。

`T-M3-PRE-01` 主机预研（报告 `docs/gpu-pre-research.md`）核实了独立上游 `https://github.com/yzddmr6/TurnipMetal`（审查快照 v1.1.0，commit `c84ebbe5011923757825a0e3c980fcba08983913`）：

- `kernel/` 的内存/驻留/地址空间/SMMU 4K 页表/时间线核心（MIT）与 `gpu_abi.h`（BSD-2-Clause-Patent）有清晰的主机可测边界与许可来源（含 `ArmSmmu4K`、`Adreno830` 起源记录），适合选择性引入以缩短 M3 内核核心周期；但上游默认 `kernel/` 调度契约是 **4 个硬件环 + Desktop 可中途抢占 + 空 job 探针**，不能默认套到 Adreno 640。
- 用户态 `driver/`、`backend/`、`compiler/` 面向 A8XX（`chipID`/`shader_abi.h` 寄存器包为 A7XX/A8XX 布局，A6XX 的 `SP_CS_NDRANGE`/`HLSQ_SHARED_CONSTS` 等地址不同）、macOS 26/27 与 Metal 4（`MetalSPI.h`），而本机 iOS 18.7.8 静态预检无公共 Metal 4 类/协议；整套照搬用户态栈代价与风险远高于收益。
- 用户对 2026-12-31 的路线提案明确选择 **B1**：保留自研 TurnipMetal 式主线与用户态自研方向，允许按文件许可选择性引入 TurnipMetal `kernel/` MIT 核心与 `gpu_abi.h`。

## 决策

- **四层架构不变**：`driver/`、`backend/`、`compiler/` 与内核侧 GPU 模块（按 `drivers/` 模块规范 + `module.json` 组织，共享版本化 GPU ABI 头）分层交互；`driver` 复用系统 Metal 框架对象/状态/着色器缓存，接口契约以目标系统 iOS 18.7.8 为准。
- **B1 允许引入的内核侧范围与义务**：
  - 允许选择性引入 `pins/gpu-userland.toml [turnipmetal]` 锁定 commit 中 `kernel/` 的可移植核心（`GpuMemory`/`GpuResidency`/`GpuSpace`/`ArmSmmu4K`/`GpuTimeline` 等候选，MIT）以及 `gpu_abi.h`（BSD-2-Clause-Patent）；具体引入文件清单、许可兼容与平台耦合修正由各内核模块任务卡逐项声明，不整目录无差别拷贝。
  - 每个引入文件必须保留原版权与许可全文、正确的文件级 SPDX（MIT 或 BSD-2-Clause-Patent，不用本仓默认 SPDX 覆盖上游 MIT 文件），并在提交说明、`ORIGIN.toml`（或模块等价来源清单）及 `Origin:` 注释记录上游 URL、commit、原路径；本地修改与引入分提交或清晰分离说明，保留上游作者归属。
  - `ArmSmmu4K` 须额外保留其上游 `UniXNU/ArmSmmu4K` 起源与 `MIT` 许可文本，接入 SM8150 SMMU 时只通过本仓 SMMU/平台所有者接口交互，不越权直接写他人模块寄存器。
- **B1 不引入的范围**：
  - 不整套引入 TurnipMetal 用户态 `driver/`、`backend/`、`compiler/`（B2 不在本阶段采纳）；用户态三层以自研为主，可参考本仓 pin 的 Mesa Turnip/freedreno 与 `a6xx.xml`（代码引入须按既有 `Origin`/pin/许可规则）。
  - 不直接照搬 macOS 专用胶水（`GpuWindows`、`GpuUserClient`/`GpuSurfaceCache` 中 macOS 版本绑定的 mangled 符号、PAC discriminator、`IOUserClient` 独立 kext 假设、`GpuCache` 页大小假定）；必须按 iOS 18.7.8 与本仓外部模块静态链接形态重写胶水并单独取证。
  - `shader_abi.h` 属 A8XX/macOS 编译 ABI 包，不作为 a640/iOS 18.7.8 事实沿用；a640 包与编译契约须依据 `a6xx.xml` 和 iOS 18.7.8 实测另立任务建立。
  - 永不引入 TurnipMetal Release 预编译 `.bundle`/dylib（`prebuilt_binaries_allowed = false` 不变）；`tools/Dockerfile` 为 `GPL-2.0-only`，**禁止复制或混入任何驱动/内核/用户态源码**，其容器构建输入只作隔离环境参考。
- **内核调度契约（先取证再定稿）**：
  - 在真机只读取证确认 raphael Adreno 640 revision/patchid 与 `ADRENO_PREEMPTION` 可用前，内核调度一律按**单硬件环 + job 边界优先级 + `progress()` 无进展挂死检测**设计（job 不可分割、一次最多一个在飞 job、ready 看队列前驱与事件 `reached`），契约模型基线见 `tests/gpu_pre/`（`T-M3-PRE-01`）。
  - 真机确认支持 preemption 后，是否实现 a6xx preempt / 多环契约另立正式任务决策；不提前在默认路径实现 4 环抢占假设。
  - `GpuClockTicks`/`GpuClockNs` 等时间换算必须基于实测时基（`mach_timebase_info` 等）实算，不硬编码 19.2MHz 假设；`GpuPageBytes`/`GpuPageSize`、IOVA 64KiB 对齐与 4GiB 边界等常数必须按 raphael XNU 与 A640 Linux/真机证据核定。
- **用户态 Metal 与编译服务 ABI 事实边界**：
  - 面向 **iOS 18.7.8**（Metal 3 代际；静态预检无 `MTL4CommandQueue` 等公共 Metal 4 类，不声明 `MTL4*`/`MTLTensor` SPI）。插件加载属性/bundle 路径/`IOAcceleratorES` 服务与 `_MTLDevice`/`MTLIOAccelDevice`/`IOGPUMetalDevice` 初始化 selector、`MTLCompiler*` 导出 C 入口签名与 `32023`/`32024` ABI 版本选择，均以 `T-M3-PRE-02` 起的 iOS 18.7.8 静态反汇编与后续真机探针证据为准。
  - 真机 GPU revision、Metal 插件加载 entitlements/AMFI 行为、编译 ABI 未经真机或反汇编证实前，报告和 manifest `limits` 必须明确标注未验证，不得进入 `daily` 默认路径。
- **Mesa 与 LLVM pin 边界**：B1 维持 `pins/gpu-userland.toml` 现有 `[mesa]`（`mesa-24.3.0`）与 `[llvm]`（`19.1.0`，与 T-M2-10 用户态工具链共享）不变。若后续单独任务决定引入 TurnipMetal `compiler/`（其内嵌 LLVM 21.1.8 BitReader），必须另立任务评审并新增独立 GPU 编译器 LLVM pin，不得直接改共享 `[llvm]` 破坏 T-M2-10/T-M2-19 基线。
- **通用约束不变**：每个模块带主机测试（含能抓缺陷的负例/mutation）与版本化 ABI；`runtime/` 安装/注入策略须声明在 `runtime/overlay.toml` 并支持备份回滚；以 GPU 提交/完成/恢复/丢帧计数与帧率/温度作为证据；上游差异对比工具（`tools/upstream-diff`）尚未实现，引用来源与本地差异用 pin/`Origin`/patch 记录，不假称有现成工具。

## 后果

- 相比纯自研，B1 复用经过上游主机测试的内存/驻留/地址空间/页表核心可缩短内核核心周期，同时承担：第三方代码许可/版权维护、上游快照与本地单环/平台改动的持续差异管理、以及跨平台页表/SMMU/时基常数复核成本。
- M2 仍先交付 CPU 合成可用；M3 在 `ci_modules` 按 profile 隔离落地前，候选 GPU 内核模块不得进入 `modules.toml` 的 `daily`/`recovery` 列表（默认 `kernel.macho` 链接路径不受污染）；未经 macOS `kernel.yml` CI 编译链接通过与真机 RAM（L5）证据，不得宣称 L3/L5 或 M3 Gate 通过。
