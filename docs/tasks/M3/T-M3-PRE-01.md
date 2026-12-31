# T-M3-PRE-01 — GPU（TurnipMetal / Adreno 640）主机侧架构与调度核心预研

- **状态**：done
- **依赖**：无（纯主机侧预研，可在独立 worktree 与 M1/M2 任务并行，不要求 M1 Gate 先通过；后续真机 RAM 集成另行立卡并依赖 T-M1-16）
- **证据**：实现提交 `e962428` + 主控验收补强提交 `5b280a3`，经主控 `--no-ff` 合并入 `main`（merge commit `7ed40e3f72f9794b8e78bb477bc86e2981366040`）；报告 `docs/gpu-pre-research.md`、模型 `tests/gpu_pre/`、测试 `tests/test_gpu_pre_research.py` 已入库；127 项 C++ 检查与 6 个注册源码 mutation（另 4 个未注册抽查 mutation 亦被击杀、clang++ ASan/UBSan 通过）全过；证据归档工作区 `调试记录/2026-12-31-gpu-pre-research/`（含 `结论.md`、`evidence.json`、`logs/acceptance_review.log`）。
- **未测/遗留**：纯主机预研，未接触真机/未写闪存，不代表 M3 或任何硬件 Gate 通过；iOS 18.7.8 结论为静态符号/字符串/plist 证据（未做反汇编签名证明或运行时加载验证），上游 HEAD `13d1782` 等差异未复核；ADR-0004 / `pins/gpu-userland.toml` 路线选择（A/B1/B2，需用户决策）、GPU `manifest`/`module.json` 与 `ci_modules` profile 隔离、M3 正式拆卡均待后续立项。主控验收时曾发现原 `e962428` 两项 mutation 漏检（队列前驱 `reached` 门禁、队列 `served_seq` 轮转被 `arrival` 掩盖），已在 `5b280a3` 补齐并复测击杀。
- **目标**：在不接触真机、不改 `daily` 默认路径、不引入预编译二进制的前提下，把 GPU 用户态/内核的 TurnipMetal 式路线核实为可复核的研究结论与可执行的主机契约模型，为后续正式 M3 任务提供三项输入：
  1. 明确的 ADR-0004 / `pins/gpu-userland.toml` 修订建议（自研借架构 vs 引入上游代码、Mesa/LLVM 基线与补丁范围、许可/来源清单），供用户/主控决策；
  2. 明确 Adreno 640（a6xx）无默认抢占条件下 TurnipMetal `kernel/` 核心的取舍清单（保留哪些可移植模块、单环 + job 边界优先级裁剪改哪些文件/测试、哪些硬件事实仍须真机复核）；
  3. 在本仓 `tests/` 内落一个自包含、确定性、带缺陷检出测试（含 mutation/负例）的单环 GPU 调度契约主机模型，作为后续正式驱动 `module.json` 核心设计的参考基线。

## 背景与已核实线索（执行时须重新核对来源，不把下述临时原型当作仓内依赖）

- **TurnipMetal 的身份与关系**：`https://github.com/yzddmr6/TurnipMetal`（作者 `yzddmr6` 与 `onepluspad-2pro-macos` 相同），是本仓 `docs/adr/0004-gpu-turnipmetal-style.md` 所引“`onepluspad-2pro-macos` TurnipMetal 式”栈的独立上游正式仓库；核查快照 `VERSION=1.1.0`，main commit `c84ebbe5011923757825a0e3c980fcba08983913`。第三方移植 `https://github.com/AristraHane/AetherMetal` 面向 **iOS 27 + Adreno 840（a8xx）**，其 `docs/PORTING.md` 只讨论第七/八代 Adreno，未覆盖 a6xx；并指出 CA shared events 依赖（未实现 shared event `signal/reaches` 时不能报高 Apple family，否则渲染服务等待）。
- **许可与 pin（来自 TurnipMetal `NOTICE` 与 `pins/`）**：原创代码 `BSD-2-Clause-Patent`；`kernel/`、`tests/kernel/`、`mesa/` 补丁 `MIT`；`kernel/ArmSmmu4K` 源自 `UniXNU/ArmSmmu4K` commit `3ba92451bd44bb742d11758fbfcd3a446ecad685`（MIT），核心另有 `Shad0w23333/Adreno830` commit `1a1321056ffc5428ae925f4680093718b46ca7c2`（MIT）来源；Mesa pin `410402205e4a54f6b596f30afbfa48903b2a574b`（MIT，68 个文件/63 个有效补丁见 `mesa/series`），LLVM `21.1.8`（`Apache-2.0 WITH LLVM-exception`）；`tools/Dockerfile` 为 `GPL-2.0-only`，**只可作容器参考，禁止混入驱动/内核代码**。本仓 `pins/gpu-userland.toml` 当前锁的是 `mesa-24.3.0`（commit `f1f246cfda65eff82fba3be1caf2d23bdeda60cc`）与 LLVM `19.1.0`，与本上游不一致，且 `prebuilt_binaries_allowed = false`。
- **本机已有临时预研原型（只作复核起点，不进 git）**：
  - 上游源码只读解包 `/tmp/opencode/tm`（`c84ebbe`）：`python3 tools/test kernel page-tables` 通过；手工 gcc 13.3 / clang 18.1.3 在 `-O1 -DGPU_HOST_TEST -Wall -Wextra -Werror -fsanitize=address,undefined` 下编译运行 `gpu-device`（34 函数/256 CHECK）与 `sparse-memory`（9 函数/76 CHECK）均通过，各连跑 10 次全过。
  - a6xx 三模型（`/tmp/opencode/a6xx-gpumachine/GpuMachine.h`，脚本 `run.sh`）：模型 1（单环 FIFO 无抢占，对齐 Linux v6.12）`gpu-device` 13 处 CHECK 失败（`promises`/`fairness`/`desktop`/`awaited`/`across`/`endless`）、`sparse-memory` 全过；模型 2（4 环仅 job 边界切换）11 处失败（`fairness`/`desktop`/`awaited`/`across`/`endless`）；模型 3（4 环 IB 边界中途抢占对照）全部通过。
  - 单环裁剪原型（`/tmp/opencode/tm-single` 内核 + `/tmp/opencode/a6xx-gpumachine-single`）：仅改 `kernel/GpuHardware.h`、`GpuTimeline.h`、`GpuScheduler.{h,cpp}`、`GpuDevice.cpp`（去掉 `describe` 的 `ring switches` 统计）5 个内核文件，以及测试 `gpu-device.cpp` 12 个函数、`sparse-memory.cpp` 1 处后，适配测试全过且连跑 10 次稳定。裁剪语义：`GpuRings` `Count=1`、新增 `progress()`、去掉 `enter/used/switches/current/promised`；`RingDepth=1`、依赖只看 `reached`、job 边界按 Desktop → 最小 `owner->used` → 队列 `served` 顺序选 job、`tick()` 连续两次无 `progress()` 报 `ring_failed`。
- **A8XX-only 陷阱（已用上游自身 pin 的 Mesa `4104022` 的 `a6xx.xml` 核对）**：`shader_abi.h` 写死 `chipID = 0x44050001`（Adreno 830）、`bitcodeVersion = 32023`、macOS `serviceFlags`；`SP_CS_NDRANGE = 0xa9d4`、`SP_CS_NDRANGE_7 = 0xa9df` 在 `a6xx.xml:4813,4865` 均为 `variants="A7XX-"`，而 A6XX `SP_CS_NDRANGE_0..6` 在 `0xb990..0xb996`（`a6xx.xml:4767-4783`）且无 `_7`；`SP_SHARED_CONSTANT_GFX = 0xab30` 在 `a6xx.xml:4990` 为 `variants="A8XX-"`，A6XX 对应 `HLSQ_SHARED_CONSTS` 在 `0xbb11`（`a6xx.xml:4992`）；`SP_*_CONST_CONFIG` 地址族同样 A6XX 在 `0xb8xx/0xb9xx/0xbbxx` 与 A7XX- 不同。`driver/` 面向 `-target arm64e-apple-macos26.0`、链接 `IOGPU.framework` 的 `IOGPUMetalDevice`、`MetalSPI.h` 对应 macOS 27.3 且含 Metal 4/光线追踪依赖。`tools/metal_backend.py` `GENERATION = '<A8XX>'`。
- **A640 环/抢占事实（源码线索，真机 revision 未取证）**：
  - A6XX 只有一组 `CP_RB_BASE..CP_RB_WPTR` 寄存器（Mesa pin `4104022` `a6xx.xml:147-153`）；context switch 寄存器存在（`CP_CONTEXT_SWITCH_CNTL 0x08a0`、`SMMU_INFO 0x08a1` 等，`a6xx.xml:320-327`）。
  - `pins/linux-reference.toml` mainline v6.12（commit `adc218676eef25575469234709c2d87185ca223a`）`drivers/gpu/drm/msm/adreno/a6xx_gpu.c:2305` 以 `nr_rings=1` 调用 `adreno_gpu_init`；`msm_gpu.h:462` 明确提及无抢占（`nr_rings==1`）代际；v6.12 无 a6xx preemption 实现，但有 `a6xx_progress()`（`a6xx_gpu.c:2082-2113` 读 `CP_IB1/2_BASE`、`CP_IB1/2_REM_SIZE`、`CP_ROQ_AVAIL_IB1/2` 比较前后状态）与 `msm_gpu.c:498-528` 的 `made_progress` 重试机制，可作为无抢占挂死检测参照。
  - Linux master `a6xx_preempt.c` 在 `nr_rings==1` 时直接返回；`enable_preemption` 默认 -1（模块说明为 A7xx+ only）或需 `ADRENO_QUIRK_PREEMPTION`；master `a6xx_catalog.c` 的 a640 quirks 只有 `HAS_CACHED_COHERENT | 4GB_VA`（`1029-1050` 附近），故默认仍 1 环。master 非本仓 pin，只作对照。
  - `pins/linux-reference.toml` raphael-dts（LineageOS `sm8150` commit `59220a048d04516e7fe1dfc094507930166a1e60`）下游 KGSL `drivers/gpu/msm/adreno-gpulist.h:418-438` 的 a640 `patchid=0` features **不含** `ADRENO_PREEMPTION`，而 `:440-460` `ANY_ID` 条目含 `ADRENO_PREEMPTION | ADRENO_ACD | ADRENO_LM`；`adreno_ringbuffer.c:385-404` 有该 feature 才设 `num_ringbuffers=num_prio_levels`（a6xx 为 `KGSL_PRIORITY_MAX_RB_LEVELS=4`）否则 1。**这只是线索**：raphael 实机 patchid/revision 与是否支持/启用 preemption 必须后续真机只读取证，禁止直接写入 `board.toml` 当真机事实。
- **本仓工具门禁边界（已核对源码，执行时不要误撞）**：
  - `kernel/module_contract.py` 校验每个 `module.json` 的 `subsystem` 必须有 `kernel/subsystems/<name>/manifest.toml`；`tests/test_tasks_board.py` 断言 `kernel/subsystems/` 恰为 **7 个 manifest** 且 `SUBSYSTEMS.md` 生成块一致。因此本预研卡**不建** `kernel/subsystems/gpu/manifest.toml`、不在 `drivers/` 新建 `module.json`。
  - `boards/raphael/modules.toml` 的 profile 列表由 `kernel/ci_modules.py` 取并集编译并链入共享 `kernel.macho`（`kernel.yml` `EXTERNAL_MODULE_OBJECTS`），模块级 profile 隔离尚未完成；本卡不动 `modules.toml`。
  - `userland/build_framework.py` 目前只支持 `executable`/`dylib`（`MH_EXECUTE`/`MH_DYLIB`）直接源码编译，不支持 TurnipMetal 式 Meson 构建 pinned Mesa + LLVM BitReader 静态库 + `.bundle`（`MH_BUNDLE`、内嵌 `libMetalCompiler.dylib` 与 `Info.plist`）；本卡只给构建方案，不改该框架。
  - ADR 索引有测试约束：`tests/test_tasks_board.py` 断言 `ARCHITECTURE` §12 只有 `ADR-0001`～`0009` 且 `docs/adr/*.md` 与链接完全一致。因此本卡**不新建 ADR 文件、不改 `ARCHITECTURE.md` ADR 表**；ADR-0004 修订提案只写进预研报告。
  - `ADR-0007` 提到的 `tools/upstream-diff` 当前不存在；若建议引入上游代码，流程里不要把它写成现成可用命令。
  - `tools/check` 对 `tests/` 等 `CODE_DIRS` 文本禁止出现旧废弃仓名字符串、家目录绝对路径、硬编码 sudo、私钥与二进制后缀文件；`tools/check` 通过 `git ls-files` 扫文件，新文件须先 `git add` 再跑门禁。

## 范围（允许修改/新建的文件）

- 新建 `docs/gpu-pre-research.md`：唯一的研究报告与决策建议文档（中文），须包含：
  - **上游关系与许可/pin 矩阵**：TurnipMetal、`onepluspad-2pro-macos`、`AetherMetal`、Mesa、LLVM、`ArmSmmu4K`、`Adreno830` 的来源 URL、commit/tag（含 `git ls-remote` 或本地 pin 核验方式）、SPDX 许可、`Origin` 写法建议、GPL 文件隔离边界；说明预编译 `.bundle`/dylib 不可用。
  - **路线对比与 ADR-0004 / `pins/gpu-userland.toml` 修订建议（只写提案文本，不改 ADR 与 pin）**：比较（A）按 ADR-0004 纯自研借架构；（B）按 MIT/BSD 引入 TurnipMetal `kernel/` 内存/时间线/空间核心（保留可复用部分）+ 自研 a640 单环调度与用户态 `driver`；评估是否建议 vendor 后改核心或重写薄核心；给出 Mesa 基线选择（现 `mesa-24.3.0` 自行适配 vs 跟上游 `4104022` + 筛选适用 a6xx 的补丁子集，列出 RT/mesh/a8xx 专属补丁不可盲套的理由）与 LLVM 19.1.0 / 21.1.8 的选择依据。
  - **内核核心取舍清单**：哪些 TurnipMetal `kernel/` 文件/逻辑在 a6xx 可原样参考（`GpuMemory`、`GpuResidency`、`GpuSpace`、`ArmSmmu4K`、时间线等）及各自 ABI/平台耦合点：`GpuClockTicks=12/GpuClockNs=625` 假定 19.2 MHz 对 24 MHz（本机应改用 `mach_timebase_info` 实算，本仓 timebase 线索为 19.2 MHz）、`GpuPageBytes` 页大小、IOVA 64 KiB 对齐与“不跨 4 GiB”（`GpuSpace.cpp` `PoolAlign`/`Line`，a6xx 须按 Linux 驱动重核）、`IOSurface.kext` mangled 符号与 PAC discriminator（`GpuSurfaceCache.cpp`）、`IOUserClient`/`newUserClient` 与静态链接模块形态差异、`ArmSmmu4K` 与 SM8150 SMMU 所有者接口边界（只走接口，不直接写别人模块寄存器）；`GpuRings` 若要保留 4 环抢占契约需要实现的硬件前提。列出单环 + job 边界优先级方案的文件/测试清单并与本机临时原型交叉核对，同时明确其中两条已知取舍的后续验证项（`owner->used` 用墙钟时长还是 GPU 计数器、单个超长 IB 下 `a6xx_progress` 可能无变化的阈值选取）。
  - **用户态构建与 ABI 差距清单**：`.bundle`/`libMetalCompiler.dylib`/Meson/patch series/LLVM BitReader 构建需求；`shader_abi.h` 的 A8XX 包/寄存器与 `bitcodeVersion`/`serviceFlags` 问题（逐项引用 `a6xx.xml` 行号）；`driver/MetalSPI.h` macOS 27.3 / Metal 4 不可用于 iOS 18.7.8；`gpu_abi.h`/`shader_abi.h` 共享头单一事实来源与 `shader_abi` 哈希进缓存 key 的借鉴方式；给出后续 M3 拆卡建议（内核核心模块卡、a640 GMU/HFI/zap/CP/SMMU 驱动卡、`.bundle` 构建链卡、iOS `driver` SPI 卡、`runtime/overlay.toml` 安装策略卡、真机 RAM 验证卡各自的前置与 Gate）。
  - **本地 iOS 18.7.8 `Metal.framework` / 编译服务契约只读预检结果**：在本机 `inputs/apple/` 下查找已有 iOS 18.7.8 IPSW（只读，不打印/入库真实序列号；如目录名含机型仅写仓库内允许的相对 `inputs/...` 引用，并在公开报告里脱敏为“本机 iOS 18.7.8 IPSW”），尝试用仓内已有 `image/` 或本机已安装工具做**只读、有界**提取（不得整盘构建 469 GB rootfs；提取到系统临时目录，完成后清理），产出：`Metal.framework`（及 `IOGPU.framework`/编译服务如存在）Mach-O 或缓存来源的 sha256、工具版本，并尽量回答三件事：① iOS 18.7.8 加载 Metal 驱动 bundle 的机制符号/类（是否存在 `IOGPU.framework`/`IOGPUMetalDevice`、`-initWithAcceleratorPort:`、`MetalPluginName` 相关字符串/类 vs `_MTLDevice` 路径，`AetherMetal` 与线索仓只作对照）；② 是否存在 `MTL4*` 类（按 iOS 18.7.8 预期应为不存在，实测记录）；③ Metal 编译器插件入口符号（`MTLCompiler*` 导出符号）及与 TurnipMetal `compiler/plugin.cpp` 4 入口的对应关系。**若**因缺非特权解包工具/权限无法在主机只读提取，记录完整脱敏命令与失败原因，将这三项显式列为报告 `open items`（不得编造或声称已验证），不阻塞其余验收。任何 Apple 二进制、提取头/完整 strings dump、IPSW 一律不进 git。
- 新建预研模型源码（自包含、纯 C++17 标准库、同步单线程状态机，不引 IOKit/Apple 头、不启线程、不依赖网络与 `/tmp` 路径）：
  - `tests/gpu_pre/include/single_ring_gpu_core.h`、`tests/gpu_pre/src/single_ring_gpu_core.cpp`、`tests/gpu_pre/README.md`（说明模型契约、来源/设计出处；若代码属自研纯逻辑写 `SPDX-License-Identifier: BSD-2-Clause-Patent`，若逐字引入第三方代码必须保留原许可与 `Origin`）。
  - 模型最小接口契约：
    1. 配置输入携带版本号与结构长度，版本/长度不符拒绝（对应 `gpu_abi` 版本握手思想），非法句柄/数量越界/重复提交拒绝且不破坏状态；
    2. 内部模型为**单硬件环 FIFO、job 不可分割（不可中途抢占）、一次最多一个 running job**；外部任务带 `render_server`（Desktop 语义）标记、队列标识、依赖事件值与预估耗时/完成步数；
    3. 选择顺序只在 job 边界发生：先 ready 的 `render_server` job，再按调用方提供的确定性公平指标（累计已服务时间或次数，模型注入单调逻辑时钟而非读取真实墙钟以保证确定性）最少的程序，再按队列轮次与到达顺序；依赖未满足（只看 reached）的任务不得上环；
    4. 提供 `step`（推进当前 job 到下一事件/完成）、`interrupt`（上报完成）、`tick`（用可注入的 `progress()` 回调做无进展计数，连续达到阈值只触发一次 `ring_failed` 通知）与 `recover(blame)`（跳过肇事 job、通知其 fault 序号并继续信号时间线，其余未跳过的等待任务可继续，关闭连接的任务不重启）；
    5. 明确的归属/引用计数或句柄释放检查（关闭后对象在无在飞引用后才释放），供内存生命周期契约测试使用。
- 新建 `tests/test_gpu_pre_research.py`（会被 `tests/` 自动发现并计入 `./tools/check` 的测试数对账）：
  - 用本机 C++ 编译器（优先 `c++`，不存在再回退 `clang++`/`g++`）以 `-std=c++17 -Wall -Wextra -Werror -O2` 编译上述模型及 C++ 测试程序（测试源可放 `tests/gpu_pre/tests/test_single_ring_core.cpp` 或嵌入编译夹具，推荐放独立文件），在 `tempfile.TemporaryDirectory` 下运行，禁止联网。
  - 必须覆盖并通过：版本/长度拒绝、Desktop 仅在 job 边界优先（运行中的 job 不被打断）、同 owner 队列轮转与多程序公平、依赖 reached 门禁、有限推进 job 不误报挂死、无进展 job 恰一次 `ring_failed` 且恢复前不再重复报、恢复跳过肇事 job 并通知 fault 序号/其余任务继续、关闭连接句柄清理与引用计数无泄漏、以及**负例/源码 mutation 测试**（在临时目录复制源码，分别做“去掉 Desktop 优先判断”“把依赖 reached 改为恒真”“把无进展计数阈值改为恒不报”等至少 3 种 mutation，每种都必须导致测试二进制非零退出，证明测试能抓缺陷）。

## 非目标 / 红线

- **不接触手机**：不调用 `tools/device`，不运行 fastboot/adb，不 RAM boot、不刷机/擦除/写闪存、不动摄像头；不声称任何真机或 M1/M2/M3 Gate 通过。
- **不动默认构建/内核路径**：不改 `boards/raphael/modules.toml`、`boards/profiles/`、`kernel/subsystems/`（保持 7 个 manifest 不变）、`docs/SUBSYSTEMS.md`、`docs/STATUS.md`、`docs/ARCHITECTURE.md`、`pins/*.toml`、`docs/adr/`（不新建 ADR 文件、不改 ADR-0004 状态）、`userland/build_framework.py`、任何 `drivers/**/module.json`、XNU 补丁或 `tools/`。ADR/pin/manifest/`module.json` 的正式修改全部留给后续经用户/主控确认的正式 M3 卡。
- **不复制禁用来源**：不复制、import、调用旧主仓或旧迁移仓的代码/补丁/脚本/rootfs 覆盖/镜像；`hackios-raphael` 只作硬件/加载机制线索且不复制其按进程名分支的实验代码。不直接依赖 TurnipMetal 的 Release 预编译 `.bundle`/dylib。
- **私有内容红线**：Apple IPSW、`Metal.framework`/dyld cache 原始二进制或完整反汇编/完整 strings 转储、私有头、Qualcomm 固件（`a640_gmu.bin`、`a640_zap.mdt` 等）、真实 MAC/序列号/设备标识不提交；研究报告只写脱敏 sha256、版本、符号/类是否存在布尔结论与来源引用。所有 `tools/check` 文本规则必须通过。
- **不做超范围实现**：不在本卡写真正的 GMU/HFI/zap/SMMU 硬件驱动、`.bundle` Mach-O 构建框架或 Metal.framework 驱动类实现；遇到需要改 pin/ADR/manifest 才能完成的事项，停下来在报告中登记并报告主控，不自行扩范围。
- 执行会话只在 `tools/worktree` 创建的专属 worktree（默认 `feat/T-M3-PRE-01`）工作，状态保持 `doing`/`review` 由主控管理：执行中可改自己卡的状态行（不得改他人卡与生成规则，若改状态行须提醒主控跑 `tools/tasks generate`）；完成后本地提交并返回固定报告，不自行合并 `main`、不自行 push（按派发指令）。

## 依赖/参考（只读加读，除范围列出的交付文件外均不修改）

- `docs/adr/0004-gpu-turnipmetal-style.md`（只读）、`docs/adr/0007-license-and-provenance.md`、`docs/adr/0008-branch-and-ci.md`；`docs/ARCHITECTURE.md` §5/§10/§12（按需段落）；`docs/subsystems/gpu.md`；`docs/PRE-MORTEM.md` 的 GPU 行（G2）。
- `pins/gpu-userland.toml`、`pins/linux-reference.toml`、`userland/README.md`、`userland/TOOLCHAIN.md`（按需段落）、`userland/build_framework.py`（只读，了解 `TARGET_KINDS`/SDK/签名约束）。
- `kernel/module_contract.py`（只读，了解为何本卡不建 `module.json`）、`kernel/ci_modules.py`（只读，了解 profile 并集链接）、`tests/test_tasks_board.py`（只读，了解 7 manifest 与 ADR 约束；除主控建卡时已更新的卡片计数外本执行不再改它）。
- `tools/build` 中 `run_drivers`（只读了解为何本卡测试改由 `tests/test_*.py` 接入 `./tools/check`）；`tools/lib/test_runner.py`（只读，确认 `tests/test_*.py` 自动发现与计数对账）。
- 参考（只读，不在其中改动）：`../onepluspad-2pro-macos`（本地 checkout `8ba1bac` 含早期 `userland/metal` 与 `Sm8750Gpu`）、`../hackios-raphael`（`experiments/metal-apps-v24/userland/SweetMetal2.mm` 与 `NativeAdrenoMetalPlugin.mm` 中关于 iOS `_MTLDevice` vs macOS `IOGPUMetalDevice` 的注释**只作线索**，须以 iOS 18.7.8 静态预检结果复核）。

## 验收

- [x] 范围外门禁零改动：`git diff --name-only`（相对执行基线）只含 `docs/gpu-pre-research.md`、`tests/gpu_pre/`、`tests/test_gpu_pre_research.py`，外加本任务卡自身的 `- **状态**` 行（如需改状态）；其余受保护文件（`modules.toml`、`kernel/subsystems/`、`SUBSYSTEMS.md`、`STATUS.md`、`ARCHITECTURE.md`、`pins/`、`docs/adr/`、`userland/build_framework.py`、`drivers/`）零改动。
- [x] `tests/test_gpu_pre_research.py` 单独运行通过，模型测试覆盖上面列出的全部契约点，且至少 3 类源码 mutation 均能使测试二进制失败（报告中记录每个 mutation 的具体改动与失败断言/退出码）。
- [x] `docs/gpu-pre-research.md` 内容完整且逐项给出来源（commit/文件/行号或命令证据），包含许可矩阵、ADR-0004/`pins/gpu-userland.toml` 修订提案文本、内核核心取舍清单、用户态 `.bundle`/a6xx 包与 SPI 差距清单、后续 M3 拆卡建议，以及本地 iOS 18.7.8 Metal 静态预检的实测结论或带完整失败原因脱敏命令的 open items。
- [x] 新增文件先 `git add` 后，`./tools/check` 全绿；`python3 tools/evidence --check` 通过；`python3 tools/tasks validate`（主控合并后再加 `--check-board`）通过；`./tools/build drivers` 结果与基线一致（未新增模块）。
- [x] 证据归档到工作区 `调试记录/<YYYY-MM-DD>-gpu-pre-research/`（`README.md`/`结论.md`、脱敏 `commands.txt`、主机测试与 mutation 日志、IPSW 只读检查日志与脱敏 sha 清单；无私有 Apple/固件二进制与序列号入库）。卡片 `done` 由主控在验收合并后改状态并补 commit 证据、运行 `tools/tasks generate`。
