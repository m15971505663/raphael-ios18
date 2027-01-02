# raphael-ios18 架构方案（重开发版）

> 日期：2026-12-28
> 目标设备：Redmi K20 Pro / K20 Pro 尊享版 / Mi 9T Pro（`raphael`，SM8150，Adreno 640，WCN3990）
> 目标系统：iOS 18.7.8 + Heartwood `xnu-11215.81.4`
> 前提：**旧仓 `UniXNU-raphael-iOS18-K20Pro` 的代码、补丁、脚本、rootfs 覆盖与二进制产物全部废弃，不作为新仓输入。** 旧仓记录的硬件事实与实验结论只作为待复核的线索，新仓须从 Linux 驱动/设备树、Apple 文档与真机复测重新取证。
> 参考项目：`onepluspad-2pro-macos`、`UniXNU-sheng`、`hackios-raphael`、`hackios-xnu-kernel`、`ios-raphael`。本方案吸取其工程方法、目录形态、验证纪律与已验证的硬件/驱动思路，不照搬其 SoC 代码。

---

## 0. 摘要

**一句话**：用一个干净的新仓，按 `onepluspad-2pro-macos` 的工程化方法 + `UniXNU-sheng` 的板级/锁定记录 + `hackios-raphael` 的已验证驱动实现思路，重新实现 `raphael` 的 iOS 18.7.8。

六条核心原则：

1. **配置即唯一事实来源**：硬件事实、面板时序、电源序列、固件规则、启动参数、子系统依赖、rootfs 覆盖，全部写入 `boards/`、`drivers/**/module.json`、`kernel/subsystems/*/manifest.toml`、`runtime/overlay.toml`，由工具校验/生成/消费。
2. **内核改动小、驱动模块化**：XNU 树内只保留少量通用适配与“链接外部驱动对象”的 hook 补丁；SoC/板级驱动作为外部模块独立编译/主机测试/链接进内核，模块清单由 `module.json` 声明，不再有几百个扁平行号补丁与 `stage-*.sh`。
3. **可移植逻辑与硬件胶水分层**：协议解析、密钥状态机、电源策略、编码器/校验逻辑放 `drivers/protocol/` 或模块的 `portable/`，在 Linux 主机秒级测试；内核胶水只做寄存器/MMIO/IOKit 翻译与事件投递。
4. **Rootfs 底包不可变 + 覆盖层版本化**：底层 iOS 18 rootfs 由固定流程构建；所有 plist、脚本、dylib、工具、时区、权限修复、early fix、固件 staging 只通过 `runtime/overlay.toml` 声明，工具负责构建/安装/校验/回滚，禁止手机手工改动。
5. **Profile 驱动启动参数**：`daily` / `debug` / `recovery` 三档；`daily` 只含已验收最小参数；任何诊断参数只允许出现在 `debug` 或 RAM 启动，验证器拒绝其进入持久发布。
6. **RAM 优先 + 证据闭环 + 可回退**：任何改动先主机测试，再 CI 构建，再 `fastboot boot` 临时启动，自动采集日志/SSH/截图/摄像头/冒烟矩阵并归档；持久刷入必须显式确认、有回退镜像与发布 manifest。

---

## 1. 前提、目标与非目标

### 1.1 前提

- 旧仓代码全部丢弃，不做补丁导入、不做 overlay 迁移、不依赖旧仓镜像/工具/CI 产物。
- 旧仓文档中的硬件参数（如 GT9886、面板、PMIC、分区布局）仅作查找线索；新仓每一项数字都要在 `board.toml`/驱动注释中给出处（Linux DTS/驱动文件与行号、Apple 模板、规格书、真机复测证据）。
- 目标硬件仍为同一台手机：`raphael`，已解锁 BL，`boot` 持久分区 + `userdata`（HFS+ 根卷，整机单系统）。关键分区备份与官方线刷包保留作救砖。

### 1.2 目标

1. **可复现**：固定 commit + 固定依赖 pin，一条命令产出同哈希的内核、boot、rootfs、runtime 覆盖层与 manifest。
2. **可测试**：纯逻辑主机秒级测试；驱动/内核在 CI 完整编译；设备冒烟自动采集证据。
3. **可回退**：任何持久写入前有回退镜像/备份；失败可经 fastboot 或发布回退清单恢复。
4. **可演进**：新增功能 = 子系统 manifest + 驱动模块 + 主机测试 + RAM 验证 + 证据，不改散落脚本。
5. **可交接**：状态与证据由工具汇总，文档不超过少量入口。

### 1.3 非目标

- 不照搬 `onepluspad-2pro-macos` 的 SM8750/4K 页/Gunyah/完整安装器体系。
- 不照搬 `UniXNU-sheng` 的整套 UniXNU 构建器/多 OS 组件体系；只采用其板级 manifest、固定 pin、porting 记录与组件边界思想。
- 不迁移 `hackios-raphael` 的旧 XNU 8796 内核胶水代码；其驱动实现与用户态组件作为重写时的参考与硬件事实来源。
- 不追求全自动无人确认刷机；持久写入保留人工闸门。
- 不在新架构内先解决 5G WCN3990 闭源固件限制、真关机等历史疑难；它们在子系统记录中登记为 `blocked`，后续按根因流程单独排查。

### 1.4 从参考项目吸收什么

| 参考项目 | 吸收 | 不照搬 |
| --- | --- | --- |
| `onepluspad-2pro-macos` | 仓库形态（`boards/`、`drivers/{common,soc,board}`、`boot/`、`image/`、`tools/`、`userland/`、`pins/`、`tests/`）；`tools/xnu-tree` 的 Git 提交式补丁工作流；模块化驱动 + `module.json` + 每模块主机测试；`board.toml` 作为硬件事实中心；构建前 preflight/缓存/分步进度；根因/最小机制/单一来源/数字有出处/测试必须能失败/无遗留 switch 的工程纪律；启动守卫与回退思路；敏感输入本地化 | SM8750/Adreno 830/WCN7850 代码；4K 页与 Gunyah；整套 installer/VM/trustcache 体系；PR 流程的繁琐部分（保留轻量版检查） |
| `UniXNU-sheng` | `board.toml` + `porting.toml` 式记录（每个子系统状态/证据/限制/下一步）；固定 `feeds`/`companion-pins` 源锁定；固件 manifest + sha256；组件 ABI 边界；每子系统 host 检查脚本；profile 覆盖模型 | UniXNU 构建器/子模块体系；SM8550 组件与驱动；多 OS 全量适配 |
| `hackios-raphael` | raphael 已验证的硬件/驱动实现思路（蜂窝/音频/相机/蓝牙/充电/触控/Wi-Fi 等）；`hakios.*` 模块划分；用户态组件/HAL 思路；主机测试脚本思路；安装器与 Android 切换经验 | XNU 8796 ABI、旧 iOS 16.5 用户态、旧构建系统；不整体切回 iOS 16.5 |
| `hackios-xnu-kernel` | 单变量轮次、预注册判决树、证据链、logdump 取证、门禁/血统校验纪律 | RAM 会话式发布流程、多轮临时镜像命名、临时开关堆积 |
| `ios-raphael` | 寄存器级硬件事实与写法（GT9886 触控、亮度 DCS、fg-gen4 电量计、PMIC/PON、v2 boot 头）；`NOTES.md` 硬件事实记录法 | CPU 软渲染作为最终形态；实验轮直接发布的流程 |

**参考方案检索与重写纪律**：主控在派发内核适配/平台与驱动缺口任务前，必须先检索上述在册参考项目（及 `pins/` 在册参考源）中是否已有现成解决方案，并把方案机制、依赖顺序与机型/XNU 版本差异核对点写入任务卡或派发说明。子 Agent **不直接 `git apply`、cherry-pick 或复制参考补丁文件/脚本/源码**，而是参考其解决方案与已核实硬件事实，针对本仓 pinned XNU ABI 和本机 `board.toml`/FDT/ADT 事实独立重写实现与测试；废弃仓与废弃产物不在检索实现来源内（详见 `AGENTS.md`「参考项目检索与实现边界」）。

---

## 2. 工程原则（硬规则）

这些原则进入 `tools/check` 的自动检查与代码评审清单，越线直接拒绝：

1. **根因与参照**：每个改动先写清“差距是什么、参照是什么（Linux 驱动/设备树某行、Apple 行为、规格书）、为什么值得做”。不做症状补偿层（重试/轮询/延迟/启发式/特例）除非能解释真实失败路径并证明没有更底层事实可用。
2. **一个数字一个出处**：延迟、超时、重试次数、阈值、限幅必须在代码注释或 `board.toml` 给出源文件行号/文档条款/实测证据；实测一次的值需重复计数并标注条件。
3. **一条路径，无多余开关**：不新增无参照的 boot-arg、NVRAM key、调试文件、fallback 状态机。若代码能读到事实（状态位/固件报告/中断）就直接读；确定的行为就只实现一种；未知就先取证。`daily` 禁止任何临时开关。
4. **一处事实一处实现**：板级事实只在 `boards/raphael/board.toml`；共享内核辅助只在 `drivers/common/`；每个职责归真实硬件/系统模块所有方；不写第二份常量、不堆叠同主题补丁、不特例化共享代码。
5. **可移植逻辑与胶水分开**：协议/状态机/策略纯逻辑独立编译与主机测试；胶水只做 ABI/寄存器/IOKit 接入。
6. **测试必须能失败**：每个新测试注明它会抓到的缺陷；断言配置自身不算测试；不可测试的硬件结论以证据（日志/寄存器/截图/摄像头）记录。
7. **不留死代码与补丁叠补丁**：无注释掉的代码、`#if 0`、预留 switch、无关重构；补丁应回到所属改动原处修改，历史像一次做对。
8. **无旧版本兼容代码**：每个 release 都是预览版，不保留只为旧版本文件/格式/布局服务的迁移/兼容代码；不兼容在发布说明写清。
9. **不改检查、不放宽安全边界**：不删/弱化检查、编译警告、断言、安全策略；不修改 hash 而不改其保护的输入；安全/权限/隔离边界改动必须单独立项。
10. **数据与存储红线**：不提交 Apple 文件、固件/NV、序列号/MAC/校准、密钥/口令/会话日志；代码写内部存储只允许明确白名单分区并在运行时校验。

---

## 3. 总体架构

### 3.1 分层与数据流

```
┌─────────────────────────────────────────────────────────────────────────────┐
│ 发布/运维   artifacts/releases/<ver>/ · manifest.json · SHA256SUMS · rollback │
│             tools/build · tools/release · tools/device · CI                  │
├─────────────────────────────────────────────────────────────────────────────┤
│ 验证        tools/check · tests/ · 子系统 host tests · device smoke · evidence│
├─────────────────────────────────────────────────────────────────────────────┤
│ 运行时      runtime/overlay.toml → runtime tar + manifest                    │
│             launchd/plists · 工具 · dylib/源码 · 时区 · early fix · firmware  │
│             底包 rootfs（image/ 一次性构建，不可变）                           │
├─────────────────────────────────────────────────────────────────────────────┤
│ 内核/驱动   kernel/patches/<xnu>/（通用适配 + 链接 hook，数量少）              │
│             drivers/common · drivers/soc/sm8150 · drivers/board/raphael       │
│             drivers/protocol（可移植） · userland/（HAL/服务/工具）           │
│             kernel/subsystems/<name>/manifest.toml（依赖/参数/测试/证据）     │
├─────────────────────────────────────────────────────────────────────────────┤
│ 引导/板级   boards/raphael/board.toml（硬件事实中心）· raphael.dts 参考        │
│             boot/{adt,darwin,uefi,pack}/ · profiles/{daily,debug,recovery}    │
│             pins/（XNU/引导基线/Wi-Fi/GPU/工具/Linux 参考 commit/hash 锁定）│
└─────────────────────────────────────────────────────────────────────────────┘
```

**两条闭环**：

- **构建闭环**：`boards + pins + kernel + drivers + boot + runtime + image → tools/check → CI → artifacts + manifest → release`。
- **设备闭环**：`release → preflight → RAM boot → 自动采集 + 冒烟 → 判定 → 持久刷入（显式确认）→ 持久复核 → 证据归档`。

### 3.2 启动链

```
原厂 XBL/ABL（不改）
  └─▶ boot 分区 Android boot v0/v2（boot/pack 生成；设备镜像实测为 v0）
        └─ 自研引导链（boot/，ADR-0003）：M1 直通链 stage0 → boot/device 固定 profile → DarwinLoader/DarwinBoot
             （UEFI/FAT/交互菜单保留为独立模块，移出 M1 设备关键路径）
             ├─ kernel.macho = XNU（pin）+ 外部驱动模块链接产物
             ├─ kernel.adt = boot/adt 由 board.toml + Apple D22AP 模板生成
             └─ bootargs = profiles + 子系统登记组合，manifest 记录
                  └─▶ XNU
                       ├─ core（通用适配/日志/调度/内存）
                       ├─ platform（SM8150 时钟/RPMh/SPMI/TLMM/PMIC/PON/RTC/电池）
                       ├─ cpu（8 核 PSCI/DVFS）
                       ├─ storage（UFS + HFS+ root）
                       ├─ usb（DWC3 device CDC-ECM）
                       ├─ display / touch（DSI/MDP/背光/GT9886/按键）
                       ├─ gpu（Adreno 640 GMU/HFI/zap/CP/合成）
                       ├─ wifi / bluetooth（WCN3990）
                       ├─ audio / camera / cellular / sensors
                       └─▶ rootfs: userdata HFS+（底包 + 版本化 runtime 覆盖）
                            └─ launchd → backboardd → SpringBoard/App
```

**职责边界**：

- 启动镜像/自研引导链/ADT/启动菜单配置归 `boot/`；内核源码与驱动归 `kernel/` + `drivers/`；用户态原生组件（HAL/插件/守护工具）归 `userland/`；iOS rootfs 修改与覆盖归 `runtime/`；rootfs 底包构建归 `image/`。
- 电源/关机/重启语义唯一归 `platform` 子系统；其它模块只调用语义接口，不直接写 PON/PS_HOLD。
- 显示/触摸/背光归 `display` + `touch`；GPU 归 `gpu`；Wi-Fi 上层只面对 `wifi` 稳定接口；跨模块调用走 `drivers/common/include/` 显式头文件。

### 3.3 目标仓库结构

```
raphael-ios18/
├── VERSION                          # 项目版本（如 0.1.0）
├── boards/raphael/
│   ├── board.toml                   # 硬件事实中心：ADT 标识/内存/分区/面板/触控/PMIC/USB/WiFi/BT/音频/相机/按键/传感器/时钟
│   ├── raphael.dts / *.dtsi         # 板级参考设备树摘录（注明来源 commit）
│   ├── modules.toml                 # 启用的驱动模块/子系统集合（默认 profile）
│   └── hardware-notes.md            # 硬件事实与证据索引（可选；未采用 status-profile.json5）
├── boards/profiles/
│   ├── daily.toml                   # 日常启动参数（最小已验收集合）
│   ├── debug.toml                   # 诊断（仅 RAM）
│   └── recovery.toml                # 恢复/看门狗模式
├── pins/
│   ├── xnu.toml                     # XNU tag/commit + darwin-xnu-build commit + macOS runner/config
│   ├── boot.toml                    # 自研引导链参考规范/测试基线 + Apple ADT 模板等输入声明（ADR-0003）
│   ├── linux-reference.toml         # 用于取证的 Linux/msm DTS 与驱动参考 commit
│   ├── wifi.toml                    # mainline cfg80211/mac80211 + wpa_supplicant 来源/版本 pin（ADR-0005）
│   ├── gpu-userland.toml            # TurnipMetal 式 GPU 栈（B1：自研主线 + 按许可引入核心）第三方/参考源码/工具链锁定（ADR-0004，优先源码构建）
│   └── tooling.toml                 # ldid、lzfse、mtools 等工具/版本/校验
├── boot/
│   ├── common/
│   │   └── include/                 # 跨阶段 freestanding C 契约头（请求/profile/内存图/ADT/bootargs/错误码）
│   ├── stage0/                      # ABL 装载的早期入口/启动选择 + tests
│   ├── uefi/                        # 自研 SM8150 UEFI（存储/FAT/显示/按键/基础运行时）
│   ├── menu/                        # 自研启动菜单与配置（选择器 + 配置生成 + tests）
│   ├── darwin/                      # 自研 DarwinLoader/DarwinBoot（内存表/参数/ADT 交接）
│   ├── adt/                         # board.toml + Apple 模板 → ADT 生成器 + tests
│   ├── pack/                        # Android boot v0/v2 打包器（raphael 设备实测 v0）+ tests
│   ├── recovery/                    # recovery 诊断载荷契约（ADR-0009；实现归 image/recovery/）
│   └── README.md
├── kernel/
│   ├── setup/                       # 第三方/生成型准备 hook（libpthread、bearssl、hfs 等）
│   ├── config/                      # XNU 配置片段（arch/soc/board/profile）
│   ├── patches/xnu-11215.81.4/
│   │   ├── series
│   │   ├── core/                    # 通用 XNU 适配（数量少，每提交有说明/license）
│   │   └── link/                    # 外部驱动对象链接 hook（稳定 ABI）
│   └── subsystems/<name>/           # manifest.toml + README.md + evidence/（可选）
├── drivers/
│   ├── common/                      # 共享内核辅助与接口头（MMIO、RPMh、SPMI、SMMU、日志、HID、block-io…）
│   │   ├── include/
│   │   ├── <module>/                # 源码 + module.json + tests/
│   │   └── tests/
│   ├── soc/sm8150/                  # SM8150 SoC 公共驱动
│   │   ├── gcc/ rpmh/ smmu/ spmi/ tlmm/ ufs/ usb/ gpu/ wcn3990/ …
│   ├── board/raphael/               # raphael 板级驱动
│   │   ├── panel/ touch/ keys/ battery/ charger/ codec/ camera/ motor/ …
│   └── protocol/                    # 可移植协议/策略库（C/C++，主机可测）
│       ├── wifi-core/               # IEEE80211 IE/RSN/WPA2/WPA3/EAPOL/Apple80211 codec
│       ├── hci-core/                # HCI/H4BC 帧与事件
│       ├── display-panel/           # DSI DCS 命令/序列、面板时序/亮度与 MDP scanout 校验
│       ├── power-policy/            # 重启类型、PON 策略、halt/fallback 计划
│       └── …
├── userland/                        # iOS 用户态原生组件（HAL/插件/服务/工具）
│   ├── audio/ camera/ wifi/ bt/ tools/ …
│   └── 每个组件 src + build + tests/
├── runtime/
│   ├── overlay.toml                 # 声明式 rootfs 覆盖清单
│   ├── src/ launchd/ config/ safari/ firmware/ …
│   ├── build.py                     # build/install/verify/rollback
│   └── tests/
├── image/
│   ├── build_rootfs.py              # IPSW → 基础 rootfs（HFS+ 稀疏镜像）+ manifest
│   ├── firstboot/                   # 首启数据初始化/权限修复模板
│   ├── recovery/                    # 最小 recovery 诊断载荷构建（ADR-0009/T-M2-02）
│   ├── layout.py                    # 分区/大小计算与校验
│   └── tests/
├── tools/
│   ├── build                        # 统一入口：preflight/kernel/drivers/boot/rootfs/runtime/release
│   ├── xnu-tree                     # sync/status/verify/export（Git 提交式补丁管理）
│   ├── check                        # validate + 规则检查 + host tests
│   ├── device                       # 设备状态/preflight/RAM启动/冒烟/日志/截图/overlay/flash/reboot
│   ├── evidence                     # 证据归档与 status 汇总
│   ├── fetch-inputs                 # 按 pins/lock 下载并校验输入
│   ├── tasks                        # 任务卡校验、列表与 TASKS.md 索引生成
│   └── release                      # release manifest 校验（validate-manifest）与 plan；assembly 未实现
├── tests/                           # 跨模块架构/工具/集成主机测试
├── docs/                            # ARCHITECTURE、一屏 STATUS、SUBSYSTEMS 状态块、生成的 TASKS 索引、adr/、tasks/、subsystems/、archive/
├── status/                          # 由 tools/evidence 在本地生成的状态/证据索引（默认不入库）
├── artifacts/                       # gitignore：kernel/drivers/boot/rootfs/runtime/release
└── .github/workflows/
    ├── host.yml                     # Linux：check + host tests + runtime build + manifest
    ├── kernel.yml                   # macOS：XNU + 驱动模块构建/主机测试/链接 → kernel artifact
    ├── rootfs.yml                   # Ubuntu：IPSW→rootfs 镜像构建（私有输入）
    └── release.yml                  # 汇总资产 → boot/runtime/release + manifest/SHA256SUMS
```

目录约定补充：XNU 等上游 pin 统一放在 `pins/xnu.toml`（**未采用 `kernel/lock.toml`**；`boards/raphael/status-profile.json5` 亦未采用）。文档职责分工：`docs/tasks/<Area>/<ID>.md` 是任务卡唯一来源，`docs/TASKS.md` 是由 `tools/tasks generate` 生成的索引；`docs/subsystems/<name>.md` 存放子系统详细说明，`docs/SUBSYSTEMS.md` 只保留子系统状态生成块与索引；`docs/STATUS.md` 保持一屏当前状态，历史状态原样归档于 `docs/archive/`；`status/` 由 `tools/evidence` 在本地生成（默认不入库）。

### 3.4 单一事实来源与锁定

- **硬件事实**：`boards/raphael/board.toml`（所有面板命令/时序/电源序列、触控参数、PMIC、USB 调优、按键、传感器、Wi-Fi/BT 引脚/供电等）；生成器（ADT、bootargs、文档表格）从它派生。
- **源锁定**：`pins/*.toml` 固定上游仓库 commit/URL 与自研组件的参考规范/测试基线、Apple 输入声明（引导链不 pin 上游 UEFI/UniXNU/DarwinBoot 代码，ADR-0003）；`tools/fetch-inputs` 下载并校验 hash；构建前 preflight 检查缺失/不一致并一次性列出所有问题。
- **私有输入**：`boards/raphael/device.lock.toml`（MAC 等）、`firmware.lock.toml`（本机固件路径+sha256）、Apple IPSW/ADT 模板、私有 rootfs 均不入库，放仓库外 `inputs/` 或工作区 `备份/`，由 gitignore/规则阻止提交。
- **子系统**：`kernel/subsystems/<name>/manifest.toml` 是构建/依赖/启动参数/测试/状态的唯一入口；`boards/raphael/modules.toml` 决定默认启用的模块集合。
- **校验（`tools/check`，秒级失败）**：
  - schema/路径/依赖图无环/模块名唯一/启动参数登记且 `daily` 无诊断项；
  - `board.toml` 数字必须带来源引用（`source = "linux:...:line"` 等）或证据链接；
  - runtime overlay target 唯一、source 存在、无路径穿越、固件组已声明；
  - 禁止内容扫描（Apple 文件、密钥模式、真实 MAC/序列号、`stage-*.sh`、临时开关进入 daily）；
  - 许可证/SPDX/引用完整。

---

## 4. 板级配置与引导（`boards/` + `boot/`）

### 4.1 `boards/raphael/board.toml`

参考 `onepluspad-2pro-macos/boards/erhai/board.toml` 的组织方式，按实际需要选择字段（不填无关字段），至少覆盖：

- **identity/ADT**：设备展示身份、`product-name`、`chip-id`、`unique_chip_id` 策略、`/chosen` 所需键（`osenvironment`、`crypto-hash-method`、`display-scale` 等）、`lp-sip`/无 SEP 相关开关、`no-effaceable-storage` 等。
- **memory/storage**：XNU owned window、物理内存自动探测、分区表布局（`boot`、`userdata` 根卷范围/大小/文件系统）、备份路径约束。
- **display**：面板型号/分辨率 1080×2340、AMOLED、DSI 命令序列（上电/初始化/亮度 0x51/睡眠）、电源上电/断电时序、背光映射、帧率/扫描输出模式、`sweetfb` 风格参数生成规则。
- **touch**：GT9886 I2C 地址/总线/引脚/时钟/复位/中断、784 字节面板配置来源、坐标映射与缩放、冷启动时序（必须基于硬件/驱动参照，不写魔法重试）。
- **platform/power**：PM8150/PM8150B、PON 键、音量键、RTC、电量计、充电输入、热区、关断/复位语义、PON 寄存器/原因值、PS_HOLD。
- **usb**：DWC3 device 模式、CDC-ECM、PHY/时钟、主机/设备角色（如需）。
- **wifi/bt**：WCN3990 SNOC/UART 传输、供电/时钟 vote、固件文件名/路径、NVRAM/校准输入（私有）、国家码/信道策略（daily 默认不启用 geoblock）。
- **audio/camera/sensors**：ADSP/编解码器/扬声器/麦克风路由、相机 CSID/ISP/前摄升降马达/闪光灯/按键/手电/振动/光感/霍尔等模块参数。
- 每个字段可带 `source`（Linux 文件行号/Apple 模板/实测 evidence ID）；`tools/check` 对关键数字强制要求来源。

### 4.2 `boot/` 模块（全部自研，ADR-0003）

- **`boot/stage0/`**：ABL 装载的早期入口与启动选择；解析嵌入的一次性 `PROFILE` 请求并交给 `boot/device`/`boot/darwin`；主机测试覆盖参数块/选择逻辑。
- **`boot/uefi/`**：自研 SM8150 UEFI 环境（UFS/FAT、显示、按键、最小运行时与设备树/内存信息传递）；保留为独立模块与 host tests，**不在 M1 设备直通关键路径**（`boot/device` 不编译/链接它）。不引入上游 Aloha UEFI/UniXNU/DarwinBoot 代码。
- **`boot/menu/`**：自研启动菜单与配置（profile/默认启动项/回退入口）；配置由 `boards/profiles/` 与 `boot/menu/menu.toml` 经 host 工具生成、不复制板级常量；保留为独立模块与 host tests，**不在 M1 设备直通关键路径**（设备镜像按构建 profile 固定请求，无 menu/default/fallback）。跨阶段 ABI/交接契约在 `boot/common/include/`。
- **`boot/darwin/`**：自研 DarwinLoader/DarwinBoot（启动参数注入、内存信息交接、Apple 设备树/ADT 传递、启动健康/回退标记的可选实现）；可参考公开规范与 `onepluspad` 接口设计，导入任何第三方代码按来源规则记录 `Origin`。
- **`boot/adt/`**：`board.toml` + Apple D22AP 模板（用户自备，不入库）→ ADT 二进制；主机测试（字段/哈希/结构校验）；禁止随意用未验证 ADT 覆盖基线。
- **`boot/pack/`**：Android boot v0/v2 镜像打包器（raphael 设备实测 header v0；支持 v0/v2 头/对齐/地址/校验公式，CLI 自动识别并消费 `board [boot]` 事实）；主机测试覆盖 v0/v2 头/对齐/大小/哈希。
- **Profile 与 bootargs**：`boards/profiles/*.toml` 定义基础参数；每个 boot-arg 在子系统 manifest 登记 `name/kind/default/owner/description/source`；`kind = daily | debug-only | diagnostic-temp`；`daily` 发布前与上一版 diff 审查。

### 4.3 构建与产物 manifest

`tools/build boot` 输出 `boot-<board>-<profile>-<version>.img` + `manifest.json`（commit、kernel sha256、ADT sha256、base/payload 哈希、bootargs 数组、启用模块、runtime 版本、固件 lock 哈希、测试结果）。归档不覆盖旧镜像，维护 `artifacts/boots/index.json`。

---

## 5. 内核与驱动架构

### 5.1 `tools/xnu-tree`（Git 提交式内核改动）

1. `tools/xnu-tree sync <dir>`：按 `kernel/lock.toml` 检出 `xnu-11215.81.4`（固定 commit）+ `darwin-xnu-build` 固定 commit；应用 dxb 基线补丁作为 base 提交；执行 `kernel/setup/` 生成型 hook；按 `kernel/patches/<version>/series` 应用补丁为独立 Git 提交。
2. 开发：在开发树中一改一提交；提交信息 `area: summary`，含动机/参考/验证。
3. `tools/xnu-tree export <dir>`：按提交归属模块导出到 `kernel/patches/<version>/<area>/NNNN-*.patch` + `.license` + `series`；应用失败即中止（无 fuzz/跳过/强制）。
4. `tools/xnu-tree verify <dir>`：从 pin 重新 sync + 应用，校验导出可复现与树哈希。

**补丁最小化**：XNU 树内只保留通用适配、必要平台 hook 与外部模块链接 hook；驱动逻辑放到 `drivers/` 外部模块。目标树内补丁数量控制在“几十以内”且按主题聚合，不再出现数百个扁平补丁。

### 5.2 外部驱动模块模型

每个驱动模块目录（`drivers/common/<m>`、`drivers/soc/sm8150/<m>`、`drivers/board/raphael/<m>`）包含：

```
<module>/
├── module.json      # 名称、子系统、源码列表、编译选项、依赖模块、导出的头文件、主机测试列表、证据要求
├── <source>.c/.cpp/.h
├── README.md        # 硬件事实/参考行号/ABI/限制
└── tests/           # 主机可编译运行的测试（若有可移植逻辑）
```

- **构建**：CI `kernel.yml` 用同一 macOS 工具链交叉编译模块对象 → `link` 步骤通过 `kernel/patches/.../link/` 的稳定 hook 将模块对象链入 `kernel.macho`；生成 `drivers-manifest.json`（模块版本、对象哈希、依赖闭包）。
- **ABI 规则**：模块间只通过 `drivers/common/include/` 或各模块公开头文件调用；禁止直接写他人寄存器；`module.json` 声明依赖，`tools/check` 检查循环依赖/未声明依赖/未导出符号。
- **命名**：SoC 公共模块用 `Sm8150*`/`sm8150_*`；raphael 板级模块用 `Raphael*`/`raphael_*`；协议/纯逻辑库用功能名（`wifi_core` 等）。Apple 系统期望的名字（如 `AppleSmartBattery`）保持 Apple 接口名。
- **导入上游代码**：保留作者/许可/提交，`ORIGIN.toml` 或 `Origin:` 记录来源；本地修改分提交；`tools/upstream-diff` 可对比后续上游。无来源/无可复现构建的预编译二进制不入库。

### 5.3 可移植协议/策略层（`drivers/protocol/`）

候选模块与测试目标：

| 模块 | 覆盖 | 主机测试 fixture |
| --- | --- | --- |
| `wifi-core` | 802.11 IE/扫描/关联、RSN/WPA2-PSK/WPA3-SAE、EAPOL-Key M1–M4 分类与密钥状态、Apple80211 命令编解码（含 592/900 字节 ASSOCIATE）、WMI/HTT key-install 完成事件状态机 | 真实/脱敏帧、ASSOCIATE 两种布局、M1–M4 向量、WMI 事件序列 |
| `hci-core` | HCI 命令/事件、H4BC 分包/重组、NVM/固件下载事件、状态机 | H4 帧、命令完成/事件序列、错误注入 |
| `display-panel` | DSI DCS 0x51/0x11/0x29/0x28/0x10 命令/序列模型、面板 timing/brightness/TE 事实校验、MDP scanout（分辨率/格式/32-pixel 行对齐/刷新）校验 | board facts/命令序列/scanout 向量 |
| `power-policy` | 重启类型选择（normal/bootloader/recovery）、PON reset type、PON spare reason、halt 回退计划 | 表驱动策略向量 |
| `touch-core` | GT9886 协议解析（版本块/事件帧/坐标/触摸点状态）、784B 配置校验 | 帧与配置 fixture |
| `net-policy`（可选） | 路由/策略（如需）；默认不做地域屏蔽 | — |

规则：纯逻辑可脱离 XNU/IOKit 编译，不包含 MMIO/锁/内存分配策略；胶水模块引用这些头文件。

### 5.4 子系统清单与依赖

| 子系统 | 关键模块/职责 | 依赖 | 主要证据/来源 |
| --- | --- | --- | --- |
| `core-kernel` | XNU 通用适配、stub、链接 hook、日志/trace、sandbox/AMFI 基础支持 | — | Apple XNU 源码、dxb、参考项目方法 |
| `platform` | SM8150 时钟/RPMh/SPMI/TLMM、板识别、PON/按键/RTC/电量计/充电、关机/重启 API | core-kernel | Linux sm8150/raphael dts、PMIC 文档、真机证据 |
| `cpu` | 8 核 PSCI、cpufreq/DVFS、拓扑 | platform | Linux/参考项目、真机 |
| `storage` | UFS、HFS+ root、flush/durability | platform | Apple 文档、真机 |
| `usb` | DWC3 device、CDC-ECM、日志/SSH/控制传输 | platform | Linux DWC3、真机 |
| `display` | AMOLED DSI/MDP、上电/初始化时序、亮度 DCS、扫描输出/缩放 | platform | Linux panel 驱动、board.toml、证据 |
| `touch` | GT9886 I2C/HID、坐标、按键 | platform | Linux goodix 驱动、board.toml |
| `gpu` | Adreno 640 GMU/HFI/zap/CP、SMMU/MMU、GPU ABI；用户态自研 TurnipMetal 式 Metal 栈（driver/backend/compiler） | platform, display | 参考项目 GPU 架构；Linux MSM/Adreno 源码；真机 |
| `wifi` | WCN3990 SNOC/QMI + mainline mac80211/cfg80211 + wpa_supplicant 兼容层、wifi-core、Apple80211 桥；2.4/5G、WPA2/WPA3 | platform, usb（可选） | mainline Linux mac80211/wpa_supplicant/WCN3990、无线规范、真机 |
| `bluetooth` | WCN3990 UART H4BC、固件下载、HCI 传输；BTServer 用户态配置 | platform | Linux BT 驱动、hci-core、真机 |
| `audio` | ADSP/音频 DSP、扬声器/麦克风/路由/音量、用户态 HAL | platform | hackios 音频实现、Linux ASoC/ADSP 资料、真机 |
| `camera` | CSID/ISP、前后摄/升降马达、闪光灯、用户态相机插件 | platform, gpu | hackios 相机实现、Linux CAMSS、真机 |
| `cellular` | MPSS、IPA/GSI2、QMI、数据/通话适配、CommCenter 适配 | platform, usb（可选） | hackios 蜂窝实现、Linux msm、真机 |
| `sensors` | 手电、振动、按键、光感、霍尔等 | platform | hackios 实现、Linux 驱动、真机 |

依赖图由各 `kernel/subsystems/<name>/manifest.toml` 声明并由 `tools/check` 校验无环；`boards/raphael/modules.toml` 决定默认启用集合。

### 5.5 关键子系统详设

#### `platform` / 电源
- `power-policy` 纯逻辑负责：restart mode、PON reset type（warm/shutdown/hard）、PON spare reason、IMEM magic、halt 回退计划；胶水模块负责 PON/SPMI 读写与 PS_HOLD。
- 语义接口：`platform_reboot(mode)`、`platform_poweroff()`、`platform_halt()`、`platform_rtc_get/set()`、`platform_spmi_read/write()`（白名单）；其它子系统不得直接写 PON/PS_HOLD。
- 每个寄存器/时序来自 Linux dts/驱动或规格书；真关机/重启用 RAM 启动单独验证，不默认进 daily 未验收路径。

#### `wifi` / `bluetooth`
- 上层：Apple80211/wifid/configd/DHCP 面对稳定 `wifi` 接口（scan/assoc/current/status/key_done）。
- 中间：`drivers/protocol/wifi-core` 承担全部可主机测试的协议/状态机；Apple80211 桥薄。
- 下层（ADR-0005，用户决定）：采用 **mainline `cfg80211/mac80211` + `wpa_supplicant`** 作为 Wi-Fi 后端，通过受控 LinuxKPI/兼容层运行在 XNU 上；WCN3990 SNOC/QMI、固件加载/供电/时钟由独立模块适配。不使用 ath10k/LinuxKPI 旧路线作为主后端。
  - `wpa_supplicant`/mac80211 版本与来源 pin 记录在 `pins/`；兼容层薄且可主机测试；
  - 固件由 `firmware.lock.toml` 校验并从本机提供，不入库；
  - 扫描/关联/握手/密钥安装全链路状态机可测试；事件/密钥安装完成源明确；
  - 5G/WPA3 与 2.4G/WPA2 同等第一等公民，不使用“禁用 5G”作为 workaround；若遇到闭源固件限制，用最小复现+证据登记 `blocked` 并评估其他固件版本/上游修复；
  - 临时隔离开关只存在于 debug 构建与证据记录，不进 daily/代码长期路径。
- 蓝牙：`drivers/protocol/hci-core` 解析 H4BC/HCI；UART 驱动负责固件下载/波特率/流控/唤醒；用户态 BTServer 配置与默认上电策略归 `runtime/` overlay（plist/env）。

#### `display` / `touch` / `gpu`
- `display`：面板上电/初始化/亮度/睡眠序列由 `board.toml` 数据驱动；`display` 驱动只实现通用 DSI/MDP 管线；扫描输出/同步模式由 profile 与子系统参数决定，主机测试检查配置/时序。
- `touch`：`touch-core` 解析/配置校验主机测试；I2C/HID 胶水薄；错误只按真实硬件路径处理，不写无限重试。
- `gpu`（ADR-0004，用户决定；2026-12-31 修订为 B1）：采用 **TurnipMetal 式四层架构 + B1 许可选择性引入**（自研主线不变；内核侧允许按 MIT/BSD-2-Clause-Patent 选择性引入 TurnipMetal `kernel/` 可移植核心与 `gpu_abi.h` 并记录 `Origin`/pin，用户态 driver/backend/compiler 以面向 iOS 18.7.8 的自研实现为主），适配 Adreno 640 + iOS 18.7.8：
  - 内核：GMU 固件、HFI、zap、CP、SMMU/MMU、GPU ABI；在真机证实 preemption 可用前采用单硬件环 + job 边界优先级（契约模型见 `tests/gpu_pre/`）；带最小提交/回收测试与超时/故障路径；
  - 用户态：`userland/gpu/driver`（面向 iOS 18.7.8 实测 Metal SPI/类继承，iOS 18.7.8 无公共 Metal 4 API，不沿用 macOS 27 `MTL4*` SPI）、`userland/gpu/backend`（Metal 命令 → Adreno 640 命令流，按 A6XX 寄存器与 Mesa Turnip/freedreno 参考实现，代码引入按规定 pin/`Origin`/许可）、`userland/gpu/compiler`（AIR → GPU 机器码插件，ABI 以 iOS 18.7.8 `MTLCompiler` 实测为准，由系统 Metal 编译服务加载）；
  - 不依赖无法溯源的预编译 dylib；各层有主机测试/夹具与版本化 ABI；仅当实现依赖/注入系统进程时在 `runtime/` 声明并保留回滚；
  - 以 GPU 提交/完成/恢复/丢帧计数、帧率/温度/功耗作为证据。

#### `audio` / `camera` / `cellular` / `sensors`
- 从 `hackios-raphael` 的验证结果提取硬件事实与协议流程，重写为模块化驱动 + `userland/` 组件；每模块先有主机测试与 RAM 冒烟，再进 daily。
- 音频 HAL/路由策略纯逻辑可主机测试；相机升降马达/CSID/ISP 时序数据放 `board.toml` 并有来源；蜂窝 QMI/IPA 协议状态机可主机测试；传感器/手电/振动简单模块配基础测试。

### 5.6 测试与门禁

| 层级 | 内容 | 入口 | 时机 |
| --- | --- | --- | --- |
| L0 | schema/依赖/参数/禁项/SPDX/敏感信息校验 | `tools/check --validate` | 秒级每次 |
| L1 | 主机单测（Python 工具 + C/C++ portable + 模块测试） | `tools/check --tests` | 秒级每次 |
| L2 | 补丁可复现（xnu-tree verify） | `tools/xnu-tree verify` | 本地/CI |
| L3 | 内核+驱动模块完整编译与链接 | `kernel.yml` | macOS runner |
| L4 | boot/ADT/runtime/rootfs 构建与哈希校验 | `release.yml` / 本地 | CI/本机 |
| L5 | RAM 启动冒烟 + 证据 | `tools/device` | 真机 |
| L6 | 持久刷入/覆盖层安装 + 复核 + 回退演练 | `tools/device` | 真机，显式确认 |

---

## 6. Rootfs 与 Runtime 覆盖层

### 6.1 底包 rootfs（`image/`）

- 输入：用户自备的 Apple iOS 18.7.8 IPSW（本地/私有 CI 输入，不入库）+ `boards/raphael/board.toml` 分区/大小约束。
- 流程：下载校验 → 解包 → 去 PAC/适配（arm64e userland，保留 Apple 文件在本地）→ 按 `board.toml` 布局组装 HFS+ 根镜像（稀疏）→ 注入首启所需最小数据 → 输出 `rootfs-base-<ver>.img` + manifest（IPSW 指纹、大小、sha256、布局、构建环境）。
- 实现可在一次性 Linux VM（QEMU/KVM，借 `onepluspad` 构建 VM 思路）或 CI Ubuntu 中完成，避免依赖宿主 root/loop；主机测试覆盖分区计算、镜像稀疏布局、manifest 校验。
- 底包不可变：所有自定义不写进底包源码，而由 `runtime/` overlay 产生；release 时 `image/build_rootfs.py --overlay` 离线合入最新 overlay 生成发行 rootfs 镜像（与 live 安装用同一 overlay 引擎/清单）。

### 6.2 声明式覆盖层（`runtime/`）

`runtime/overlay.toml` 条目类型：

| kind | 语义 |
| --- | --- |
| `file-replace` | 备份后 `rm` + 写入目标文件；字段 `source/target/owner/mode/sign/source_refs` |
| `symlink` | `target -> link_target`（时区等） |
| `service-policy` | 声明 LaunchDaemon 启用/禁用/可见性，由工具合并生成 plist（替代整文件替换） |
| `plist-edit` | 对现有 plist 确定性设置/删除键（typed） |
| `firmware-stage` | 按 `boards/raphael/firmware.toml` + 本机 `firmware.lock.toml` 校验并复制私有固件 |

工具链：

- `runtime/build.py build --version <ver>` → `artifacts/runtime/<ver>/{manifest.json,payload/,runtime.tar}`；固定 tar 元数据双次构建字节一致；构建侧完成 `ldid -Cadhoc` 签名（所有可执行必须带 `-Cadhoc` 与正确 entitlements）。
- `install --via ssh`：只读预检 → 写前备份旧文件到 `/private/var/tmp/raphael-overlay-backup/<ver>/` → 临时文件写入 → `rm` 目标 → 移动 → 回读 sha256 校验 → 全成功写 `applied.json`；任一步失败按备份逆序自动回滚。
- `verify`：核对 live 文件 sha256/mode/owner、symlink、固件哈希、launchd 服务状态，输出 `checked/errors/ok` JSON。
- `rollback`：按备份清单恢复/删除，保留日志。
- 手机侧禁止手工编辑；出现未登记改动用 `verify` 报错并纳入 overlay。

覆盖层内容范围（初始清单）：

- launchd 服务可见性/禁用集合、BTServer 偏好/环境、Wi-Fi 相关 plist；
- 网络辅助脚本（DHCP 触发/等待）、时区 symlink；
- 早期启动修复 job：设置 `rowalign` 等内核运行时参数、修复 Shared/SystemGroup 容器 `nobody:000` 权限、创建健康标记/日志（幂等）；另提供按需修复工具处理新装 App 容器权限；
- Safari/WebContent 修复：wrapper 源码、无 JIT dylib 源码、注入脚本、entitlements，全部从源码构建并核对哈希；WebContent 不 execve（保留 audit token）；
- 用户态工具：`fbsopen`、`sbswake`、`sweettouch`、`sweetreboot`、`sweetdhcp` 等全部从 `userland/tools/` 源码构建，经 overlay 安装并 manifest 记录；
- 音频/相机/蜂窝/蓝牙用户态插件、HAL 与配置文件；
- 固件 staging（Wi-Fi/BT/私有 NV 分组；私有文件只在 `firmware.lock.toml` 记录本机路径+sha）。

### 6.3 首启与数据初始化

`image/firstboot/` + runtime early job：仅在首次启动/需要时创建 Data 基础目录/权限、生成健康标记；幂等且失败可见；不长期驻留大进程。健康标记 `/private/var/tmp/raphael-boot-healthy` 记录 boot 版本/kernel sha/时间，供 `device smoke` 与回退流程检查。boot 版本与 kernel sha 由 `boot/integrate.py` 写入嵌入 ADT 的 `/chosen/raphael-boot-version` 与 `/chosen/raphael-kernel-sha256`（不新增 boot-arg），XNU `core/0006` 在启动早期从 `/chosen` 读取并以只读 sysctl `kern.raphael_boot_version`/`kern.raphael_kernel_sha256` 暴露；`image/firstboot.py` 校验 pinned XNU RELEASE 入口 `/sbin/launchd` 与 1777 `/private/var/tmp`，earlyfix 读取 sysctl 写标记（缺失/非法/写失败为 degraded/非零，保留旧标记）。

---

## 7. 构建、CI、发布与回退

### 7.1 本地工具入口（`tools/build`）

- `tools/build preflight`：检查宿主工具/空间/网络/输入，一次性列出所有问题并退出，不做半成品构建。
- `tools/build kernel`：Linux 本地做语法/单文件检查，完整编译在 macOS runner；可复用 CI artifact。
- `tools/build boot` / `drivers` / `rootfs` / `runtime`：分步执行，打印 `==>` 进度；按输入内容哈希缓存与复用；产物输出到 `--output`/`artifacts/`（源码树外）。`tools/build release` 当前只支持 `--dry-run`（调用 `tools/release plan` 做发布输入计划/缺口检查）与 `--validate-manifest`；**release 组装（assembly）尚未实现**。
- `tools/release` 当前实现：`plan --profile <p>`（校验现有 kernel/runtime/boot/rootfs manifest 并报告缺失，不写发布产物）与 `validate-manifest <path>`（严格 release manifest schema 校验）。
- `tools/build --from-source`：全源码；`--prebuilt`：仅用于本地快速迭代（使用 release 的预构建包，带 hash 校验）；发布必须 from-source 或记录所用 artifact 链。

### 7.2 CI workflows

1. **`host.yml`**（Ubuntu 24.04，每 push/PR）：`tools/check`（validate + tests）→ `tools/build runtime` → 上传 runtime artifact + manifest。
2. **`kernel.yml`**（macOS 15 runner，内核/驱动路径变更或 dispatch）：`xnu-tree sync` → 应用系列 → 编译外部驱动模块（含 host 可测子集）→ 链接 `kernel.macho` → `kernel-manifest.json`（commit、xnu commit、补丁树哈希、模块清单/哈希、编译日志摘要、kernel sha256）。
3. **`rootfs.yml`**（Ubuntu，手动/私有输入）：下载校验 IPSW → 构建 rootfs 镜像 + manifest，artifact 私有保存（不公开分发 Apple 文件）。
4. **`release.yml`**（dispatch/tag）：输入 kernel_run_id/profile → 构建 boot + runtime + release manifest + SHA256SUMS + rollback.json；不包含 Apple 文件/私有固件/密钥。
5. 设备验证不在托管 CI：本机 `tools/device` 执行并归档证据。

### 7.3 发布与回退

- **当前实现边界**：`tools/release` 当前仅实现 `plan` / `validate-manifest`（release assembly 尚未实现，`tools/build release` 对应 `--dry-run` / `--validate-manifest`）；以下发布目录与产物清单为目标契约，不代表现状已能一键组装 release。
- **版本**：`VERSION`（如 `0.1.0`）；发布目录 `artifacts/releases/<version>/`：
  `manifest.json`、`SHA256SUMS`、`boot-<profile>.img`、`rootfs-<ver>.img`（本地私有）、`runtime-<ver>.tar`、`rollback.json`、`NOTES.md`。
- **manifest 字段**：项目版本/commit、profile、kernel run + sha256、xnu pin、patch 树哈希、驱动模块清单哈希、board config 哈希、ADT sha、boot sha、rootfs sha、runtime manifest sha、bootargs、启用模块、firmware lock 哈希、测试结果（L0–L5）、已知限制。
- **发布前门禁**：L0–L4 全绿；至少一次 RAM 启动 L5 冒烟通过（SSH、主屏/Settings、触控、显示无异常、RTC/电池、无 panic；网络功能按里程碑逐步加入）；与上一版 daily bootargs diff 审查；回退镜像与 rootfs/overlay 备份存在且哈希记录。
- **回退设计**（适配 raphael 无独立 ESP/启动计数的现实）：
  1. **主机侧回退索引**：`artifacts/boots/index.json` 记录每个已验证镜像及上一版；`tools/device flash-boot --confirm` 自动记录当前 `boot` sha 与回退命令；回退 `tools/device flash-boot --image <prev> --confirm`。
  2. **Rootfs 健康标记**：开机早期 job 写 `/private/var/tmp/raphael-boot-healthy`；`device smoke` 检查；若新镜像无法到 SSH/主屏，设备超时并提示回退。
  3. **Rootfs 覆盖回滚**：overlay `rollback` 可恢复任意已安装版本；关键文件备份在手机 `/private/var/tmp/raphael-overlay-backup/`。
  4. **现有分区备份 + 官方线刷包**只读保留；禁止 `oem lock`、`fastboot fetch`。
  5. 可选后续：在自研 boot/菜单与 rootfs 配合下做启动尝试计数，失败时自动选上一版；不阻塞当前发布。

---

## 8. 设备验证与证据闭环

### 8.1 `tools/device`

```sh
tools/device state                 # fastboot / USB ECM SSH / Wi-Fi SSH / 设备状态
tools/device preflight             # 电量、解锁、备份、当前 boot/kernel sha、回退镜像、存储空间
tools/device ram-boot --image ...  # fastboot boot（不写闪存），自动启动日志采集
tools/device logs --follow         # USB UDP 5140 内核日志 / SSH
tools/device ssh -- <cmd>          # USB 优先，Wi-Fi SSH 回退
tools/device shot --out ...        # 软件截图（kernel/sweetshot）+ 摄像头抓帧
tools/device smoke --profile daily # 自动冒烟矩阵，输出 evidence.json + 截图/日志
tools/device overlay install|verify|rollback --via ssh
tools/device flash-boot --image ... --confirm   # 持久写入（preflight + 显式确认）
tools/device reboot [normal|bootloader|recovery|poweroff]
```

**硬规则**：禁止 `fastboot oem lock`、`fastboot fetch`；`fastboot getvar all` 重定向文件不接管道；破坏性操作前必须 preflight；不自动重试破坏性操作；超时给出恢复步骤（电源+音量下 10–15 s 进 fastboot 等）。

### 8.2 传输与观测通道

- 物理画面：摄像头单帧抓取（默认不常驻摄像头服务；需要实时预览才临时启动，用完关闭）；`gpucopy` 类模式下软件截图可能读旧扫描缓冲，以摄像头为视觉准绳。
- 内核日志：USB CDC-ECM `ue0`（主机 `192.168.7.1` / 手机 `192.168.7.2`），UDP 5140 实时日志；启动早期日志在 fastboot 后立即开抓。
- 用户态：SSH（仅自己的公钥；USB 优先，Wi-Fi SSH 回退）、`sysctl`/截图/文件校验。
- 崩溃/黑屏：按救砖 skill 流程处理，不连续盲刷。

### 8.3 冒烟矩阵（随里程碑扩展）

每个 profile/子系统验证项必须客观可判定，至少包括：

- 启动：fastboot boot → 内核日志关键里程碑 → SSH 上线时间 → 无 panic/无崩溃循环。
- 基础：主屏/锁屏绘制、触控/按键、Settings 打开、Safari 本地 + HTTPS、时区/时间、电池/RTC。
- 显示/GPU：无接缝/无黑块（摄像头确认）、GPU 提交/完成计数增长、无丢帧/无恢复、boost 档位。
- 网络：Wi-Fi 扫描/关联/ DHCP/默认路由/HTTP 200、蓝牙 job running/开关/扫描、USB 网卡/SSH 重连。
- 扩展（按里程碑）：音频播放/录音/路由、相机预览/切换、蜂窝数据/飞行模式、传感器/手电/振动、充电、待机/唤醒。
- 长稳：功能清单要求的 72h 烤机、20 次冷启动、10 次系统切换等。

### 8.4 证据与状态

- 本机证据目录 `调试记录/<YYYY-MM-DD>-<topic>/`：`README.md/结论.md`（假设、单一变量、预注册判决、结论、遗留、回退 sha）、`commands.txt`（脱敏）、`camera/*.jpg`、`screenshots/*.png`、`logs/*.log`、`evidence.json`（机器可读摘要）。
- `status/` 由 `tools/evidence` 从 evidence 与 manifest 在本地汇总生成（默认不入库）；`docs/SUBSYSTEMS.md` 的 `GENERATED:SUBSYSTEMS` 标记块由 `tools/evidence --write-subsystems-md` 生成，各子系统长文详情在 `docs/subsystems/<name>.md`；`docs/STATUS.md` 只保留一屏当前状态，历史原文归档在 `docs/archive/`；任务索引 `docs/TASKS.md` 由 `tools/tasks generate` 从 `docs/tasks/` 生成。文档不手工堆长日志。
- **单变量协议**：改动前写清假设、单一变量、预期判决、回退镜像、停止条件；一轮只变一个因素；结论以日志/寄存器/截图/摄像头互证为准；失败先分类再下一步。

---

## 9. 安全、隐私与存储红线

1. **不入库**：Apple IPSW/rootfs/ADT/私有头、Apple 预编译闭源扩展、高通/厂商固件、NV/校准、设备序列号/MAC、SSH 密钥/口令、会话日志/个人路径/备份镜像。脚本获取本地输入可以，提交产物不行。
2. **私有输入**：`inputs/`（IPSW、DSD/ADT 模板、固件、预构建包）与 `boards/raphael/{device,firmware}.lock.toml` 全部 gitignore；`tools/check` 扫描禁止内容。
3. **固件与上游来源**：固件 manifest 记录文件名/组/sha256；导入上游代码保留作者/许可/`Origin`；预编译用户态组件（GPU 后端、dylib）必须能溯源或从源码构建，否则不进入发布。
4. **存储安全**：工具写存储只允许白名单分区（`boot`/`userdata`/覆盖层目标）；运行期驱动默认只读，需写入时校验分区类型/名称；GPT/其它分区不动；关键分区备份与官方线刷包只读保留。
5. **刷机红线**：写闪存前必须用户确认 + 备份 + 回退；禁止 `fastboot oem lock` / `fastboot fetch`；不运行含作者硬编码口令/路径的脚本；仅自有设备与合法来源固件。
6. **安全边界说明**：无 Secure Enclave、AMFI/Sandbox/KeyStore 放宽是研究移植需要；研究机不存放真实敏感数据、不作支付主环境。
7. **网络策略**：不做默认地域 IP 屏蔽（旧 geoblock 思路不进入新内核默认路径）；如需要网络策略仅在用户态/可选配置实现。

---

## 10. 开发阶段与里程碑

> 重开发从零开始；每阶段有明确退出条件，**未通过某里程碑 Gate 不得宣称该 Gate 通过，也不得把依赖未验证硬件能力的产物作为已验收 daily 发布**。主机侧纯逻辑、工具链与独立模块可在独立 worktree 任务中提前并行开发，但合入共享内核镜像默认路径须遵守当前已验证基线约束（模块级 profile 隔离在后续内核模块契约任务中完成）。硬件事实在对应阶段重新取证并写入 `board.toml`/证据。

| 阶段 | 目标 | 主要交付 | 退出条件（Gate） |
| --- | --- | --- | --- |
| **M0 工程底座** | 仓库/工具链/锁定/CI 骨架 | 目录结构；`boards/raphael/board.toml` 初版；`pins/*.toml`；`tools/check` + host tests；`host.yml`；`tools/xnu-tree` + `tools/build` 骨架；`kernel.yml` 编出纯 XNU + 最小外部模块链接验证；`boot/pack`、`boot/adt` 生成器 + tests | Linux `tools/check` 全绿；macOS CI 从 pin 构建出 `kernel.macho`（含一个 hello 模块）；纯工具主机测试通过；不依赖旧仓代码 |
| **M1 引导与内核地基** | 从 fastboot 到内核日志 | **自研引导链最小直通链路**（boot/stage0 → boot/device 固定 profile → boot/darwin；UEFI/FAT/menu 移出关键路径）；ADT 生成；boot v0/v2 打包；CPU 8 核/PSCI；platform 最小时钟/PMIC/PON/RTC；UFS + HFS+ 只读挂载；USB ECM + 内核日志 UDP 5140；recovery profile（SSH/诊断用户态载荷延后至 M2，2026-12-28 决策） | RAM 启动：自研引导链加载内核并进入内核日志 + USB 日志/UDP 5140；RTC/时间正确；无 panic；恢复/回退镜像可启动（SSH 验收移入 M2） |
| **M2 存储/显示/触控/I/O 基础** | 进入 iOS 用户态并点亮屏幕 | UFS/HFS+ 读写与根卷挂载；PMIC 电量计/充电输入；display DSI/MDP + 上电/背光/亮度；touch GT9886 + 按键；`image/build_rootfs.py` 产出可启动 rootfs；最小 recovery 诊断载荷（init/网络/SSH，T-M1-15 延后）；CPU 合成下 SpringBoard/Settings；runtime overlay 最小集（容器权限/early job/工具） | 普通重启进入主屏/锁屏；触控/按键可用；Settings 可打开；SSH/截图/摄像头证据归档；rootfs 校验通过；回退演练 |
| **M3 GPU 合成与核心日常** | 完整 UI 流畅 + 网络/蓝牙/浏览器 | `gpu` 模块（GMU/HFI/zap/CP/SMMU）+ **自研 TurnipMetal 式 Metal 栈**（kernel ABI/driver/backend/compiler 分层）；scanout/合成稳定（帧率/无接缝/无丢帧计数）；`wifi` 2.4G（**mainline mac80211 + wpa_supplicant** 兼容层 + `wifi-core`）扫描/关联/DHCP/HTTP 200；`bluetooth` H4BC/驱动 + BTServer 配置；Safari/WebContent 修复从源码构建；Settings 全功能页 | RAM 启动 + 持久验证：主屏/Settings/Safari 正常；2.4G 自动/手动连接 + DHCP + HTTP 200；蓝牙开/扫描稳定；GPU 计数健康；发布首个 preview release |
| **M4 全功能补齐** | 音频/相机/蜂窝/传感器/5GHz | audio（ADSP/扬声器/麦克风/HAL）；camera（前后摄/升降）；cellular（MPSS/IPA/QMI/数据）；sensors（手电/振动/光感/霍尔）；Wi-Fi 5GHz/WPA3、断开重连；充电策略/温控/待机 | 各子系统 RAM 冒烟通过并进 daily；Wi-Fi 2.4/5G + WPA2/WPA3 验证；音频/相机/蜂窝/传感器逐项证据；已知限制明确记录 |
| **M5 稳定与日用固化** | 可长期日用的 release | 回归/性能/功耗基线；72h 烤机/20 次冷启动/10 次切换；完整发布/回退 manifest；文档/状态自动生成；`功能清单.md` 验收映射 | P0 全过、P1 ≥90%；新仓可完全重建发布；回退/救砖演练通过；旧仓不参与构建 |

**立即可执行的初始任务（M0）**：

1. 建新仓骨架与 `VERSION`、`boards/raphael/board.toml` 最小 schema（先填身份/内存/分区/面板/触控/PMIC/WiFi-BT 字段与来源）。
2. 写 `pins/*.toml`（XNU `xnu-11215.81.4`、darwin-xnu-build、Linux 参考 DTS 仓库、工具链、Apple ADT 模板等私有输入；引导链自研不再 pin 上游 UEFI/UniXNU/DarwinBoot）。
3. 实现 `tools/check`（schema/禁项/SPDX/敏感内容/依赖/参数校验）与 `tools/xnu-tree` sync/verify/export 原型，加主机测试。
4. 实现 `tools/build` preflight + runtime 构建最小骨架；`host.yml` 跑通。
5. 在 macOS CI 打通 vanilla XNU 编译 + 最小外部模块链接 hook + `kernel-manifest.json`。
6. 实现 `boot/adt` 与 `boot/pack` 最小版本（生成/校验/打包 boot image），为 M1 RAM 启动做准备。

---

## 11. 风险与对策

| 风险 | 影响 | 对策 |
| --- | --- | --- |
| 重开发从头验证硬件耗时 | 周期长 | 按 M0→M5 分层；每层只做当前 Gate 所需最小功能；旧仓记录只作线索不等依赖；优先复现关键事实（显示/触控/存储/USB/GPU/Wi-Fi） |
| 外部模块链接/XNU ABI 不稳定 | 编译/加载失败 | M0 先做 hello 模块 spike；链接 hook 单补丁、带 ABI 版本/校验；模块 manifest 检查符号/依赖 |
| 5G WCN3990 闭源固件限制 | 5G 不可用 | 与 2.4G 同等架构设计；按根因取证 + 上游修复/其他固件版本评估；每日以 2.4G 兜底并明确限制 |
| 引导链全部自研风险高 | 无法进入内核/变砖 | M1 先做最小直通链（stage0→boot/device 固定 profile→DarwinLoader→内核日志；UEFI/FAT/menu 保留为独立模块）；每层 host tests + RAM 启动；保留旧可用 boot/备份作为回退；分阶段补齐菜单/显示/存储 |
| GPU 用户态自研 TurnipMetal 式复杂度高 | 合成不可用/性能差 | 先 CPU 合成保证 M2 可用；GPU 内核驱动→backend→compiler 逐层点亮；模块 ABI 与主机测试先行；绑定 Mesa/参考源码，避免闭源预编译；先稳定计数再优化帧率 |
| Wi-Fi 改走 mac80211/wpa_supplicant 无现成 raphael 路径 | 进度/兼容层风险 | M3 前先做最小 LinuxKPI/mac80211/wpa_supplicant 编译+主机测试 spike；wifi-core/Apple80211 桥保持稳定边界；WCN3990 固件/供电单独模块化；每日以可验证后端为准并记录限制 |
| Rootfs 构建资源大（IPSW/稀疏镜像/loop） | 本地难构建 | 用一次性 Linux VM/CI 构建；主机测试覆盖算法；构建产物不入库；支持 `--dry-run`/缓存 |
| HFS+ 无 journal/异常断电 | 数据损坏 | 正常关机/重启；覆盖层事务备份/回滚；研究机不做主数据存储 |
| 无 PAC 的 JIT/签名问题 | Safari/WebContent 崩溃 | 源码级修复（容器 URL/NoJIT 注入），按 SDK/entitlements 重新签名，纳入 overlay 与 CI 构建校验 |
| 3GB RAM 压力/jetsam | 后台脚本/daemon 被杀 | early fix 改为早启幂等 job + 按需工具；避免常驻大进程；日志轻量 |
| 长 CI 循环 | 迭代慢 | 主机 L0/L1 秒级 + 本地单文件语法检查 + 缓存；合并小改动再跑 macOS CI；设备证据自动化 |
| 范围蔓延/旧习惯回流 | 架构退化 | 阶段 Gate；`tools/check` 阻止 stage 脚本/诊断参数/未登记改动/预编译黑盒；每轮单一变量 |

---

## 12. 架构决策记录（ADR）

编号与 `docs/adr/` 文件一一对应（统一使用四位编号 `ADR-0001`～`ADR-0009`；废止旧表把 `ADR-012`～`ADR-019` 映射到 `0003`～`0009` 文件的错误写法）：

| 编号 | 决策 | 理由 / 详细文档 |
| --- | --- | --- |
| ADR-0001 | **旧仓全部废弃，新仓从零重开发**：旧仓代码/补丁/脚本/rootfs 覆盖/镜像产物不作为输入，旧文档仅作待复核线索 | 避免历史债务延续；详见 [`adr/0001-clean-room.md`](adr/0001-clean-room.md) |
| ADR-0002 | **最小 XNU 树内补丁 + 外部驱动模块 + 可移植协议层**：XNU 改动经 `tools/xnu-tree` Git 提交导出补丁；驱动以 `module.json` 组织并配主机测试；纯协议/策略逻辑放 `drivers/protocol/` 薄胶水调用 | 降低补丁耦合、秒级主机反馈；详见 [`adr/0002-driver-module-model.md`](adr/0002-driver-module-model.md) |
| ADR-0003 | **引导链全部自研重写**：自研 stage0/UEFI/menu/DarwinLoader/DarwinBoot/ADT/pack，不复用上游 Aloha/UniXNU/DarwinBoot 代码；当前 M1 设备路径为 `boot/device → boot/darwin` 固定 profile 直通链 | 用户决定（2026-12-28）；详见 [`adr/0003-boot-chain-self-developed.md`](adr/0003-boot-chain-self-developed.md) |
| ADR-0004 | **GPU 采用 TurnipMetal 式架构（B1：自研主线 + 按许可引入核心）**：内核 + driver/backend/compiler 分层与共享 ABI，允许按许可引入 `kernel/` MIT 核心（记 `Origin`/pin），用户态面向 iOS 18.7.8 自研为主、优先源码构建 | 用户决定（2026-12-28；2026-12-31 修订为 B1）；详见 [`adr/0004-gpu-turnipmetal-style.md`](adr/0004-gpu-turnipmetal-style.md) |
| ADR-0005 | **Wi-Fi 后端采用 mainline mac80211/cfg80211 + wpa_supplicant**：经受控 LinuxKPI/兼容层运行，wifi-core/Apple80211 桥保持稳定边界 | 用户决定（2026-12-28）；详见 [`adr/0005-wifi-mac80211-wpa-supplicant.md`](adr/0005-wifi-mac80211-wpa-supplicant.md) |
| ADR-0006 | **Rootfs 构建在一次性 Linux VM/容器中完成**：不依赖宿主 sudo/loop；底包不可变，系统改动经 `runtime/overlay.toml` 声明与事务化安装/校验/回滚 | 参考项目方法与本机 Docker/KVM 验证；详见 [`adr/0006-rootfs-vm-container-build.md`](adr/0006-rootfs-vm-container-build.md) |
| ADR-0007 | **许可证与来源规则**：项目许可 BSD-2-Clause-Patent；第三方导入保留 Origin/许可/commit；预编译必须可溯源；私有输入与 Apple/固件/设备标识不入库；不做默认地域 IP 屏蔽（geoblock 不进新内核默认路径） | 合规、供应链与隐私边界；详见 [`adr/0007-license-and-provenance.md`](adr/0007-license-and-provenance.md) |
| ADR-0008 | **分支策略、CI 与私有输入**：`main` + 短生命周期特性分支（主机任务可独立 worktree 并行），提交前 `./tools/check`；`host.yml`（Ubuntu）+ macOS runner 验证；私有输入放 gitignored `inputs/` 由 `tools/inputs` 校验 | 轻量工作流与密钥/设备信息隔离；详见 [`adr/0008-branch-and-ci.md`](adr/0008-branch-and-ci.md) |
| ADR-0009 | **Recovery 诊断载荷 ABI 与构建链**：采用 XNU/Darwin 用户态 arm64 Mach-O + 确定性 USTAR/manifest 契约（契约文档 `boot/recovery/README.md` 位于 `boot/recovery/`，契约头 `raphael_recovery_payload.h`，构建实现位于 `image/recovery/`，Dropbear pin 在 `pins/tooling.toml`）；拒绝独立 Linux initramfs/内核内 SSH | M2 诊断链路与主线一致；详见 [`adr/0009-recovery-payload-abi.md`](adr/0009-recovery-payload-abi.md) |

> ADR 详细文档位于 `docs/adr/0001-…` 至 `0009-…`（文件名与上表一一对应）。

**工程原则索引（非独立 ADR 文件，不与 `docs/adr/` 编号混用）**：以下原则已在第 2 节与各 ADR 中覆盖，不再占用 ADR 编号：

- `boards/raphael/board.toml` 是硬件事实唯一来源，关键数字必须有来源（§2.4、§3.4、§4.1）。
- Profile 控制启动参数，`daily` 禁止诊断/临时开关（§0 原则 5、§4.2）；一条路径、无多余开关（§2.3）。
- RAM 优先、持久写入显式确认、发布 manifest + 回退索引 + rootfs 健康标记 + 覆盖层备份（§0 原则 6、§6、§7.3、§8）。
- 所有可执行/固件/用户态组件可溯源或从源码构建（§9.3、ADR-0007）；不引入 SM8750/4K 页/Gunyah/完整安装器体系（§1.3）。

---

## 13. 验收清单（Definition of Done）

一个功能/修复完成需同时满足：

- [ ] 归属子系统/模块 manifest 已登记（依赖、源码、测试、启动参数、来源引用、证据）。
- [ ] `tools/check`（validate + host tests）通过；新增逻辑有能失败的测试。
- [ ] 内核/驱动改动：`xnu-tree verify` 可复现、CI 编译链接通过、导出补丁干净。
- [ ] Rootfs 改动：唯一经 `runtime/overlay.toml`，build 确定、install/verify/rollback 通过。
- [ ] RAM 启动冒烟通过并归档证据（镜像/内核/ADT/bootargs sha256、日志/截图/摄像头、`evidence.json`）。
- [ ] 持久改动：preflight 通过、用户确认、回退镜像/备份记录、重启复核、回退演练可执行。
- [ ] 无诊断开关进入 daily；无未来源数字/预编译黑盒/私有数据/禁止命令；文档/状态/`功能清单.md` 已更新。

---

## 附录 A：关键 Schema 示例

### A.1 `boards/raphael/board.toml`（片段）

```toml
schema_version = 1

[project]
name = "raphael-ios18"
device = "raphael"
soc = "sm8150"

[adt]
# Apple D22AP 模板由本机 IPSW 提供，放 gitignored inputs/apple/<d22ap-template-dir>/，不入库
template = "inputs/apple/<d22ap-template-dir>/base-d22ap.adt"
model = "iPhone10,3"
# ... /chosen /product 字段，带来源引用 ...

[memory]
xnu_owned_size = "0xbe000000"

[storage]
boot_partition = "boot"
root_partition = "userdata"
root_fs = "hfsplus"

[display]
resolution = [1080, 2340]
panel = "AMOLED"
# 时序/命令/电源序列，source 指向 Linux 驱动或证据
on_commands = []

[touch]
ic = "GT9886"
i2c_bus = "qup19"
addr = 0x5d
# 引脚/时钟/配置来源

[keys]
# PON KPDPWR/RESIN、PM8150 GPIO6 volume-up

[wifi]
chip = "WCN3990"
transport = "snoc"
firmware_group = "wifi"

[bluetooth]
chip = "WCN3990"
transport = "h4bc"
firmware_group = "bt"
```

### A.2 `kernel/subsystems/wifi/manifest.toml`（片段）

```toml
schema_version = 1
name = "wifi"
status = "porting"            # todo | porting | done | blocked
description = "WCN3990 SNOC/QMI + mainline mac80211/cfg80211 + wpa_supplicant (ADR-0005) + wifi-core + Apple80211 bridge"
depends = ["platform", "usb"]

modules = ["soc/sm8150/wcn3990", "protocol/wifi-core", "board/raphael/wifi-bridge"]
protocol_tests = ["wifi-core: assoc_592_900", "wifi-core: rsn_sae_eapol", "wifi-core: wmi_key_events"]
device_smoke = ["wifi_scan", "wifi_join_2g_dhcp_http200", "wifi_reconnect"]

[[boot_args]]
name = "wifi"
kind = "daily"
default = "0"
owner = "wifi"
source = "driver enable"

[[boot_args]]
name = "wifi_loud"
kind = "debug-only"
default = "0"
owner = "wifi"
source = "diagnostic logging"

[[evidence]]
date = "2026-12-28"
kind = "device-smoke"
ref = "调试记录/2026-12-28-wifi-bringup/evidence.json"

next_action = "Wire wifi-core into backend; reproduce 2.4G association with host-testable state machine"
limits = ["5GHz/WPA3 not yet verified"]
```

### A.3 `runtime/overlay.toml`（片段）

```toml
schema_version = 1

[[entry]]
id = "launchd-services"
kind = "service-policy"
target = "/System/Library/xpc/launchd.plist"
# 服务可见性/禁用策略声明，由 runtime/build.py 合并生成目标文件

[[entry]]
id = "sweet-earlyfix"
kind = "file-replace"
target = "/usr/local/libexec/raphael-earlyfix"
source = "runtime/src/raphael-earlyfix.sh"
owner = "root:wheel"
mode = "0755"
description = "早期修复 rowalign/容器权限/健康标记，幂等"

[[entry]]
id = "timezone-localtime"
kind = "symlink"
target = "/private/var/db/timezone/localtime"
link_target = "/var/db/timezone/zoneinfo/Asia/Shanghai"
owner = "root:wheel"

[[entry]]
id = "firmware-staging"
kind = "firmware-stage"
group = ["wifi", "bt", "private_nv"]
```

### A.4 发布 manifest（摘要）

```json
{
  "schema": 1,
  "version": "0.1.0",
  "date": "2026-12-28",
  "board": "raphael",
  "profile": "daily",
  "commit": "<git sha>",
  "kernel": {
    "ci_run": "<run-id>",
    "sha256": "<sha256>",
    "xnu": {"version": "xnu-11215.81.4", "commit": "d4514f0b..."},
    "patch_tree_sha256": "<sha256>",
    "modules_manifest_sha256": "<sha256>"
  },
  "boot": {"sha256": "<sha256>", "bootargs": ["..."]},
  "adt": {"sha256": "<sha256>"},
  "rootfs": {"base_sha256": "<sha256>", "overlay_manifest_sha256": "<sha256>"},
  "runtime": {"version": "<ver>", "manifest_sha256": "<sha256>"},
  "firmware_lock_sha256": "<sha256>",
  "tests": {"host": "pass", "kernel_ci": "pass", "ram_smoke": "pass"},
  "rollback": {"previous_boot_sha256": "<sha256>", "overlay_backup": "<ver>", "notes": "tools/device flash-boot --image ... --confirm"}
}
```

### A.5 `evidence.json`（摘要）

```json
{
  "date": "2026-12-28",
  "topic": "m2-ram-smoke",
  "mode": "ram-boot",
  "image": {"file": "boot-0.1.0-daily.img", "sha256": "<sha256>"},
  "kernel_sha256": "<sha256>",
  "bootargs": ["..."],
  "checks": {
    "ssh_seconds": 28,
    "panic": false,
    "settings_open_seconds": 4.0,
    "display_frames": "ok",
    "touch_errors": 0,
    "wifi_dhcp": true,
    "http_status": 200,
    "rtc_time": "CST correct"
  },
  "verdict": "pass",
  "artifacts": ["camera/", "screenshots/", "logs/"],
  "notes": "visual confirmed via camera"
}
```

---

## 附录 B：文档与状态维护

- `AGENTS.md` + `docs/tasks/<Area>/<ID>.md`：最小上下文开工入口；任务卡是任务范围、依赖、验收与状态的唯一来源。
- `docs/TASKS.md`：由 `tools/tasks generate` 根据任务卡生成的紧凑索引（工作流、活动任务、里程碑/Gate 链接、done 汇总），禁止手工编辑。
- `docs/SUBSYSTEMS.md`：仅保留由 manifest/`tools/evidence` 维护的子系统状态生成块与子系统详情链接；长文详情在 `docs/subsystems/<name>.md`，跨模块原说明归档在 `docs/subsystems/history-notes.md`。
- `docs/STATUS.md`：一屏当前阶段、用户待操作阻塞、验证基线与待取证指引；历史完整状态原样归档在 `docs/archive/status-2026-12.md`。
- `docs/adr/`：§12 中 ADR-0001～ADR-0009 对应的正式决策文档（编号与文件名严格一致）。
- 本机大文件：`调试记录/`（证据）、`刷机/`（镜像/发布产物）、`备份/`（关键分区/原厂包），均由根工作区 AGENTS 红线保护。
