# M1 引导与内核地基 — 总看板与 Gate 追踪

> 本文件保存原 `docs/TASKS.md` 的 M1 总看板与 Gate 勾选清单原文；单卡状态与验收详情以本目录下 `T-M1-*.md`（含 `T-M1-PRE-01.md`，原列于“待条件任务”节）任务卡为准。
> 待决与风险登记原文见 [`RISKS.md`](RISKS.md)；活动任务索引见自动生成的 [`docs/TASKS.md`](../../TASKS.md)。

## 4. M1 总看板

> 阶段目标：**M1 引导与内核地基**（见 `docs/ARCHITECTURE.md` 第 10 节）：自研引导链最小链路、ADT、boot v2 打包、CPU 8 核/PSCI、platform 最小时钟/PMIC/PON/RTC、UFS + HFS+ 只读挂载、USB CDC-ECM + 内核日志/SSH、recovery profile。

| ID | 任务 | 状态 | 依赖 | 主要交付 |
| --- | --- | --- | --- | --- |
| T-M1-01 | profiles/bootargs/子系统清单与校验规则 | done | M0 Gate | `boards/profiles/*.toml`、`boards/raphael/modules.toml`、M1 子系统 manifest、`tools/check` 规则与测试（已验收 `0c49448`） |
| T-M1-02 | 驱动模块框架与主机测试/CI 扩展 | done | T-M1-01 | `module.json` 校验、`tools/build drivers`、通用化 `kernel.yml`/`kernel-manifest.json`（已验收 `9da98ec`） |
| T-M1-03 | `power-policy` 可移植策略模块 | done | T-M1-02 | `drivers/protocol/power-policy`（restart/PON/halt 纯逻辑）+ host tests（已验收 `3e4849b`） |
| T-M1-04 | `tools/device` 只读骨架 | done | M0 Gate | `state`/`preflight`/`logs`/`ssh`（只读）+ mock tests（已验收 `43951a3`） |
| T-M1-05 | Boot 交接契约与 `boot/menu` 选择器 | done | T-M1-01 | 自研 stage0/UEFI/menu/darwin 共享契约头 + profile 选择逻辑 + host tests（已验收 `71cd8ef`） |
| T-M1-06 | `boot/stage0` 最小入口 | done | T-M1-05 | ABL 入口/一次性启动请求/交接 UEFI 的最小 freestanding 实现 + host tests（已验收 `8a9b3a5`） |
| T-M1-07 | `boot/uefi` 最小环境 | done | T-M1-05 | 内存图/设备路径/块设备/FAT 只读/基础运行时最小实现 + host tests（已验收 `aefddae`） |
| T-M1-08 | `boot/darwin` 最小交接 | done | T-M1-05 | bootargs 组装、内存交接、ADT 传递、XNU 入口交接 + host tests（已验收 `410e91b`） |
| T-M1-09 | `tools/build boot` 与引导链集成打包 | done | T-M1-06/07/08 | 自研引导链组件 + kernel + ADT + profile bootargs → 确定性 boot v2 镜像/manifest（已验收 `7d28f36`） |
| T-M1-10 | `platform`：SPMI/PMIC/PON/RTC 最小驱动 | done | T-M1-02, T-M1-03 | SPMI/PMIC/PON/RTC 最小驱动、platform 语义接口、host tests、CI 链接（已验收 `32d5319`） |
| T-M1-11 | `platform`：最小时钟/RPMh | done | T-M1-10 | UFS/USB/CPU bring-up 所需最小时钟/RPMh vote 模块 + host tests（已验收 `57317fe`） |
| T-M1-12 | `cpu`：PSCI 8 核 bring-up | done | T-M1-10, T-M1-11 | 8 核 PSCI 启动/拓扑最小实现 + host tests（已验收 `61e2f94`） |
| T-M1-13 | `storage`：UFS + HFS+ 只读根卷 | done | T-M1-10, T-M1-11 | UFS 最小驱动、HFS+ 只读根卷挂载（复用 XNU HFS+）（已验收 `eef349a`） |
| T-M1-14 | `usb`：DWC3 device + CDC-ECM + UDP 日志 | done | T-M1-10, T-M1-11 | DWC3 device、CDC-ECM、内核日志 UDP 5140 传输（已验收 `a01be3f`） |
| T-M1-15 | M1 最小 recovery 诊断载荷（init/网络/SSH） | blocked | T-M1-13, T-M1-14 | 用户决策 2026-12-28：SSH/recovery 用户态载荷延后至 M2，不阻塞 M1 Gate |
| T-M1-16 | M1 RAM 启动冒烟与 Gate 证据（无 SSH） | doing | T-M1-04, T-M1-09～14, T-M1-23～35, T-M1-PRE-01 | 2026-12-30/31 用户授权有界 RAM-only 闭环；T-M1-35 已验收（run `52875929901` 裸机 kernel）；ADT CPU facts（timebase 19200000、8 CPU、MPIDR）修复 `2ba34b7`；retry-9 到达玫瑰 `XNU_START_ENTRY` 后停住（无蓝/bringup/日志），根因定位为开源 start.s 32 MiB L2 block 偏移不一致并修复 `1d515c6`（kernel padding 0xF84000、kernel_base 0x81004000、virt_base 0xfffffe0006000000）；retry-10 已于 2026-12-31 执行并到达 arm_init 蓝标（未过 USB/UDP 5140），后续主线已推进至 `T-M1-81`（唤醒 `ml_wait_max_cpus` 进 `bsd_init`）；本卡 `doing` 仅为 M1 Gate 最终总验收，勿重复 retry-10 |
| T-M1-27 | 引导链 XNU 镜像布局修复（Mach-O 段加载/flatten + boot_args/ADT 可映射重排） | done | T-M1-16 阻塞取证（`3484110`） | Mach-O 段 flatten（BSS/入口/哈希/manifest 校验）+ boot_args/ADT 可映射重排 + host tests/mutation + 真实 kernel artifact 构建/映射验证（已验收 `50d3c17`） |
| T-M1-28 | ABL boot handoff 兼容修复（appended FDT 单变量 + 证据化镜像布局） | done | T-M1-16 retry-1（`51b5fed`） | stock 只读解析确认 appended FDT；device target 显式 `--fdt` + gzip 后追加/校验/manifest；真实 kernel 重建镜像 5,517,312 B sha256 `68b34ab6…`，仅 kernel_size/id 变化；host tests/mutation 通过（已验收 `c5f0efb`）；ABL 真机接受度待 T-M1-16 |
| T-M1-29 | RAPHAEL-specific FDT 生成/叠加与镜像构建（FDT 兼容性单变量） | done | T-M1-16 retry-2（`8b35d33`）, T-M1-28（`c5f0efb`） | stock base + dtbo #15 overlay 生成 RAPHAEL FDT（717,892 B sha256 `12e9f21d…`，board-id 0x28/msm-id 0x153/2042 节点等）并纳入 device manifest/校验；镜像 5,738,496 B sha256 `5d35857e…`，双构建一致（已验收 `b77ecb5`）；retry-3 证明 ABL 接受并离开 fastboot |
| T-M1-30 | Post-handoff 早期可观测性：root mount 前 USB 内核日志通道/阶段诊断 | done | T-M1-16 retry-3（`6c81236`）、T-M1-24/26/27/29 | XNU 补丁 core/0004 改为 `bsd_init` root mount 前（`net_init_run` 后）启动 USB/log sink；ring 保留/bringup 日志早期 flush、失败不阻止 root mount；host/mutation 测试 + kernel CI 成功（已验收 `167ed8a`/`189bf07`，CI run `52752763643`）；retry-4 实测无新内核日志，失败早于该钩子 |
| T-M1-31 | 引导链/XNU 早期阶段指示：ABL splash framebuffer 进度条（屏显）+ bringup 早期阶段色标 | done | T-M1-16 retry-4（`fa54f2a`）、T-M1-27/30 | `drivers/common/early-stage` + `boot/device`/bringup 阶段色标（white/yellow/cyan/green/blue/magenta/orange/purple/teal/red失败条带）；board/pins 来源化 splash fb `0x9c000000`/`0x2400000`/RGBA8888/4320 stride；host tests/mutation + kernel CI 成功（已验收 `387d45c`/`891436f`，CI run `52764614183`）；retry-5b 实测捕获 white→cyan→black |
| T-M1-32 | Post-cyan 定位：boot chain 异常向量/更细阶段 + XNU arm_init 早期色标 | done | T-M1-16 retry-5b（`ae39b13`）、T-M1-31（`387d45c`） | boot chain VBAR_EL1/EL2 异常向量 + 持久异常红白条带/halt；stage1 绿→浅绿阶段色/失败原因底色；XNU `arm_init` 入口蓝标（core/0001 更新）；host tests/mutation + kernel CI 成功（已验收 `63a5ccf`/`67a4030`，CI run `52780457790`）；retry-6 捕获异常条带（实测 blue/white → BGRX 颜色顺序） |
| T-M1-33 | 引导链异常诊断/修复：BGRX 色序修正 + 异常故障码屏显（vector/ESR/ELR/FAR/阶段）与早期异常根因排查 | done | T-M1-16 retry-6（`38d229a`）、T-M1-32（`63a5ccf`） | 根因：MMU-off Device 内存未对齐多字节访问 alignment fault（旧链 32 条 LDUR/STUR，首条在 `raphael_stage0_prepare`）→ `-mstrict-align` + freestanding mem* + 回归扫描；BGRX 色序修正（`board.toml`/writer/表）；异常故障页 12×20 黑白格 30B record（RFLT/version/slot/stage/EL/ESR/ELR/FAR/SPSR/CRC16）+ `tools/decode-stage-fault.py`；测试/解码 roundtrip；单变量镜像 5,742,592 B `7b17ad20…`（已验收 `edf9928`）；retry-7 证明修复生效并到达 `BOOT_STAGE1_PREPARED`/XNU 跳转 |
| T-M1-34 | XNU `start.s` 最早阶段色标（BGRX 新 kernel）+ XNU 早期停滞定位 | done | T-M1-16 retry-7（`1c7aeed`）、T-M1-33（`edf9928`） | 修正：开源 start.s 在 VMAPPLE/KDK 未编译（start.o 由 KDK 提供）；新增 `osfmk/arm64/raphael_start.s` 入口 stub 设为 `_raphael_start`：MMU/cache off 写 BGRX 玫瑰 `XNU_START_ENTRY` 全屏后 `b __start`（保护 x0/寄存器/SP/EL/DAIF），保留 arm_init 蓝；新 kernel `10fd7006…`/image `bf0ca5bd…`；kernel CI `52820958881` 成功（已验收 `bf9235d`/`61f5104`）；retry-8 证实入口 stub 真机执行、卡在 KDK start.o 的 VMAPPLE PAC HVC |
| T-M1-35 | 裸机 RAPHAEL XNU 机器配置（去 KDK/VMAPPLE）与无 KDK 内核构建 | done | T-M1-16 retry-8（`9f96459`）、T-M1-34（`bf9235d`）、T-M1-33 | 裸机 `RAPHAEL` 机器配置（`nos_arm_asm`+`nos_arm_pmap`、无 VMAPPLE/PAC/APPLEVIRTUALPLATFORM、不 force-load KDK；开源 `start.s`/pmap/asm；最小 board_config/MASTER/编译缺口修复/导出过滤）+ 入口色标 + CI/manifest/tests；实现 `245a1e9`，kernel CI run `52875929901` 成功（`kernel.macho` 13,631,984 B `590949c0…`，入口 `0xfffffe00073d9488` 开源 `start.s` marker，全镜像 `hvc=0`/`mov #0xc100=0`/无 PAC，13 模块 marker 命中），`tools/xnu-tree verify` 7 patches tree `0e38f718…`/core `d5f3e4a5…`；证据回填 `95b4139`；未接触设备/未写闪存 |
| T-M1-17 | 引导链主机端到端集成与 stage0 payload 生成 | done | T-M1-05, T-M1-06, T-M1-08, T-M1-09 | `stage0` payload 生成器 + stage0→menu→darwin→XNU 入口 mock 端到端 host 测试（已验收 `2e4f63f`） |
| T-M1-18 | DarwinLoader → XNU `boot_args` 映射与入口 ABI 适配 | done | T-M1-08, T-M1-17 | 按 pinned XNU 源码定义映射 handoff/config/ADT → Apple `boot_args` 与 arm64 入口寄存器约定 + host tests（已验收 `925070e`） |
| T-M1-19 | 真机 boot/ABL 布局只读取证（boot v2/加载地址/AVB） | done | T-M1-04, T-M1-PRE-01 | 只读采集 fastboot getvar 与本地 boot 备份解析；board.toml 记录来源化 boot v2/AVB 事实；证据归档（已验收 `9f0d2d7`） |
| T-M1-20 | `boot/pack` Android boot v0/v2 支持与 `board [boot]` 事实消费 | done | T-M1-09, T-M1-19 | v0 header pack/parse/validate + v0/v2 地址/页大小/校验公式 + CLI 自动识别 + 测试（已验收 `ebe83c4`） |
| T-M1-21 | `tools/device` 受控 `ram-boot`（RAM 启动，不写闪存） | done | T-M1-04, T-M1-20 | `fastboot boot` 安全封装（校验镜像/设备/超时/恢复提示/合并输出/绝不写 flash）+ mock tests（已验收 `c5c06b4`） |
| T-M1-22 | M1 启动初始化序列 host 集成测试（platform/clock/CPU/UFS/USB 后端串接） | done | T-M1-10～T-M1-14 | 跨模块 mock 后端初始化顺序/失败传播/只读挂载/USB 日志帧 host harness + tests（已验收 `57cfdae`） |
| T-M1-23 | 真机引导镜像布局与 ABL→引导链入口集成 | done | T-M1-09, T-M1-17～20 | 有来源的 ABL 可加载镜像/真实内存布局/入口契约、引导链组件加载与确定性真机镜像 + host tests（已验收 `dae4ac0`） |
| T-M1-24 | XNU 内核启动适配与 `platform`/`clock`/`cpu` 真机后端胶水 | done | T-M1-10～12, T-M1-18, T-M1-23 | 最小 XNU 启动/链接 hook、`boot_args` 消费、SPMI/GCC/RPMh/PSCI 真机后端胶水 + CI 链接（已验收 `f68e6b5`，kernel CI run `52438770108`） |
| T-M1-25 | XNU UFS/HFS+ 只读根卷内核胶水 | done | T-M1-13, T-M1-24 | UFSHCI/QMP PHY 只读块路径与 XNU HFS+ 只读挂载绑定 + host tests/CI（已验收 `e6273b4`，kernel CI run `52456949721`） |
| T-M1-26 | XNU USB DWC3/CDC-ECM 胶水与 UDP 5140 内核日志 | done | T-M1-14, T-M1-24 | HS PHY/事件/TRB/EP0/IOKit/DMA、运行时 MAC 注入、UDP 5140 日志通道 + host tests/CI（已验收 `cb8d22f`，kernel CI run `52469188788`） |
| T-M1-PRE-01 | 设备只读基线与 `device.lock.toml` 补全 | done | 设备连接 | 只读设备基线（已验收 `bf254e9`）；见第 7 节 |

### M1 Gate 追踪（ARCHITECTURE 第 10 节）

- [x] profiles + 子系统 manifest + bootargs 登记/校验规则落地（T-M1-01，验收 commit `0c49448`）
- [x] 驱动模块框架 + 主机测试 + kernel CI 编译/链接所有启用模块（T-M1-02，验收 commit `9da98ec`，CI run `52252872999`）
- [x] 自研引导链 `stage0`/`uefi`/`menu`/`darwin` 最小链路 + `tools/build boot` 确定性产物（T-M1-05～09，验收 commit `71cd8ef`/`8a9b3a5`/`aefddae`/`410e91b`/`7d28f36`）
- [x] `platform`/`cpu`/`storage`/`usb` 最小模块通过主机测试与 kernel CI 编译/链接（T-M1-10～14，验收 commit `32d5319`/`57317fe`/`61e2f94`/`eef349a`/`a01be3f`）
- 延期至 M2（2026-12-28 用户决策，非 M1 Gate）：最小 recovery 诊断载荷 init/网络/SSH（`T-M1-15`）；M1 保留 USB ECM + 内核日志 UDP 5140（T-M1-14）
- [x] 真机胶水任务线完成：`T-M1-23` 已验收（`dae4ac0`，引导镜像/ABL 入口）；`T-M1-24` 已验收（`f68e6b5`，kernel CI run `52438770108`）；`T-M1-25` 已验收（`e6273b4`，kernel CI run `52456949721`，UFS/HFS+ 只读挂载胶水）；`T-M1-26` 已验收（`cb8d22f`，kernel CI run `52469188788`，USB/ECM/UDP 5140 日志胶水）
- [ ] 真机 RAM 启动（`fastboot boot`，不写闪存）：自研引导链进入 XNU、8 核、RTC/时间、UFS+HFS+ 只读根卷、recovery/回退镜像可启动、无 panic（T-M1-35 裸机内核已验收；ADT CPU timebase/8 核修复 `2ba34b7`；retry-9 到达玫瑰 `XNU_START_ENTRY` 后定位并修复开源 start.s 32 MiB L2 块偏移布局 `1d515c6`；retry-10 镜像 `24e33504…` 待用户重进 fastboot 后执行）
