# M2 存储/显示/触控/I/O 基础 — 总看板与 Gate 追踪

> 本文件保存原 `docs/TASKS.md` 的 M2 总看板与 Gate 勾选清单原文；单卡状态与验收详情以本目录下 `T-M2-*.md` 任务卡为准。
> **规则时点说明**：下方“设备离线期间的执行边界（2026-12-29 主控约定）”与“默认串行：一次只派一个执行会话”均为 **2026-12-29 历史约定**，原文保留供追溯；现行并行规则与 Gate 口径以根 `AGENTS.md`、[`docs/ARCHITECTURE.md`](../../ARCHITECTURE.md) 第 10 节和生成的 [`docs/TASKS.md`](../../TASKS.md) 第 1 节为准（用户已批准独立 worktree 并行主机任务，Gate 未验证不得宣称通过）。

## 6. M2 总看板

> 阶段目标（ARCHITECTURE 第 10 节）：**M2 存储/显示/触控/I/O 基础**——UFS/HFS+ 读写与根卷挂载；PMIC 电量计/充电输入；display DSI/MDP + 上电/背光/亮度；touch GT9886 + 按键；`image/build_rootfs.py` 产出可启动 rootfs；最小 recovery 诊断载荷（原 `T-M1-15`）；CPU 合成下 SpringBoard/Settings；runtime overlay 最小集（容器权限/early job/工具）。
> **设备离线期间的执行边界（2026-12-29 主控约定）**：手机当前无法连接电脑，`T-M1-16` 保持 `todo`；先串行执行不依赖真机的 M2 主机侧任务（可移植核心、主机测试、CI 构建链接、工具/文档/构建链）。任何需要真机取证的硬件事实只可引用 pinned Linux/DTS/规格书/既有证据，未取证项登记 `docs/STATUS.md`，不得声称真机验证通过；真机验证统一留 `T-M2-16`（并等待 `T-M1-16` 与用户确认）。M1 Gate 未完成前不得宣称 M2 Gate 通过。
> 默认串行：一次只派一个执行会话；每个任务完成后主控检查 `git log`/`git diff`、验收命令与证据，再更新本看板状态。
> **Userland 工具链决策（T-M2-10，2026-12-30 用户选择方案 B）**：真实 arm64e/iOS Mach-O/dylib 构建采用 **macOS CI runner（`macos-15-intel`）Xcode iPhoneOS SDK** 构建，产物经 artifact 上传且校验/签名流程可复现；`T-M2-19` 落地 CI 构建环境与样例验证后解除 `T-M2-02`/`T-M2-11`/`T-M2-12` 的真实二进制构建前置。仍禁止来源不明预编译二进制；Apple SDK 仅用于 runner 构建、不提交仓库。

| ID | 任务 | 状态 | 依赖 | 主要交付 |
| --- | --- | --- | --- | --- |
| T-M2-01 | Recovery 诊断载荷 ABI、payload 契约与 ADR | done | T-M1-13, T-M1-14, T-M1-23（主机侧） | 目标 ABI/payload 格式/init 注入/网络与 SSH 构建链决策 ADR + 契约文档，解阻原 T-M1-15（已验收 `877f6a4`） |
| T-M2-02 | Recovery 最小诊断载荷构建（原 T-M1-15） | done | T-M2-01, T-M2-10, T-M2-19（方案 B 用户已选） | `image/recovery` 最小 init/Dropbear 2024.86 源码构建/network.conf/LaunchDaemon/公钥输入校验 + 确定性 USTAR tar/manifest + host tests + macOS CI `recovery.yml` artifact（已验收 `a8d7159`/`e586fd6`，CI run `52627729806` 成功）；真机验证留 T-M2-16 |
| T-M2-03 | `runtime/` overlay 引擎完整化（声明式构建 + 安装/校验/回滚事务） | done | T-M0-07 | 补齐 `service-policy`/`plist-edit`/`firmware-stage` kind；确定性 manifest/tar；install/verify/rollback 事务引擎（mock SSH）+ 测试（已验收 `5b15e97`） |
| T-M2-04 | `image/` rootfs 构建最小链路（IPSW→稀疏 HFS+ 根镜像） | done | T-M0-03, T-M0-04, ADR-0006 | `layout.py` 布局校验、`build_rootfs.py` 解包/组装/VM 或容器编排/dry-run/manifest + 主机测试（已验收 `c283778`；真实 Apple 载荷组装拆至 T-M2-18） |
| T-M2-05 | `storage`：UFS/HFS+ 读写与 flush/durability 内核胶水 | done | T-M1-25 | `sm8150_ufs` 写/flush/durability 核心 + HFS+ 读写挂载绑定 + host tests + kernel CI 已验证（已验收 `d95701d`）；真机证据留 T-M2-16 |
| T-M2-06 | `display` 可移植核心与板级事实 | done | T-M1-02, T-M1-11 | `drivers/protocol/display-panel` DSI DCS/时序/scanout 校验核心 + `board.toml [display]` 来源化事实 + host tests + CI 链接（已验收 `0e4f2a4`） |
| T-M2-07 | `touch` GT9886 可移植核心与板级事实 | done | T-M1-02, T-M1-10 | `drivers/protocol/touch-core`（版本块/事件帧/坐标/触摸点状态/784 B 配置校验）+ `board.toml` 来源化事实 + fixtures + host tests（已验收 `5a533e5`） |
| T-M2-08 | `platform` 电量计/充电（PM8150B SMB5 + FG gen4）可移植核心 | done | T-M1-10 | `drivers/soc/sm8150/charger-fg` SMB5 USBIN/ICL/充电策略与 FG gen4 读取核心 + `board.toml [power]` 来源化事实 + host tests（已验收 `39b1083`） |
| T-M2-09 | `cpu` 最小 cpufreq/DVFS（OSM 硬件 DVFS/OPP） | done | T-M1-12 | `soc/sm8150/cpu` 新增 OSM DVFS/OPP 核心与 `board.toml [cpu.dvfs]` 来源化 55 OPP/3 域事实 + host tests（已验收 `892eb09`） |
| T-M2-10 | Userland 构建工具链 pin 与宿主构建框架 | done | T-M0-02 | 工具链 pin/宿主构建框架/`tools/build userland`/fake 工具链测试（已验收 `9301123`）；真实 iPhoneOS SDK 工具链阻塞，待用户选方案（`userland/TOOLCHAIN.md`） |
| T-M2-11 | Userland 基础工具源码实现（fbsopen/sbswake/sweettouch/sweetreboot/sweetdhcp） | done | T-M2-10, T-M2-19 | `userland/tools/` 五工具源码 + `targets.toml`/entitlements + C/Python host tests + macOS CI `userland-tools` artifact（已验收 `edf9dc3`/`05d128b`，CI run `52610792708`/`52612190689` 成功） |
| T-M2-12 | Safari/WebContent 修复源码构建（wrapper + NoJIT dylib + 注入签名） | done | T-M2-10, T-M2-19 | `userland/safari/` wrapper/NoJIT dylib/sweetinject/entitlements + host tests + macOS CI `userland-safari` artifact（已验收 `6ac3546`/`c6d7ec1`，CI run `52616987733`/`52617674155` 成功） |
| T-M2-13 | `runtime/overlay.toml` 最小真实覆盖集（launchd 策略/时区/earlyfix/固件 staging） | done | T-M2-03 | 7 条 overlay（五 kind 全覆盖）+ earlyfix 脚本/plist + `service-policy disabled-map` 引擎扩展 + 构建/verify/幂等测试（已验收 `e9a76eb`） |
| T-M2-14 | XNU 根卷读写与用户态启动最小路径（launchd/firstboot/健康标记） | done | T-M2-04, T-M2-05, T-M2-18 | `/sbin/launchd` 入口契约 + `/chosen` boot 元数据 + XNU 补丁 0006 + earlyfix 健康标记 boot/kernel 字段 + host tests + kernel CI 通过（已验收 `1c88077`/`74d126a`）；真机证据留 T-M2-16 |
| T-M2-15 | `tools/device`/`tools/evidence`/`tools/build` 主机侧扩展（冒烟/覆盖层/截图/重启/release 骨架） | done | T-M1-04, T-M1-21 | `device overlay/shot/reboot/smoke`、`remote_agent.py`、`tools/evidence` 状态生成、`tools/release`/`build release --dry-run` + host tests（已验收 `0a721f7` + `4ea420b`） |
| T-M2-16 | M2 真机 RAM/持久验证与 Gate 证据 | todo | T-M2-01～15, T-M2-17, T-M1-16, 设备恢复 + 用户确认 | 真机单变量验证（主屏/锁屏、触控/按键、Settings、SSH/截图/摄像头、rootfs/回退演练）并归档证据；写闪存须用户明确确认 |
| T-M2-17 | USB ECM BSD `ue0` ifnet 桥与用户态网络路径（ADR-0009 独立前置） | done | T-M1-26 | `sm8150_usb_ifnet` 可移植核心 + XNU `ue0` ifnet/dlil 胶水，UDP 5140 sink 共存；host tests + kernel CI 通过（已验收 `728b73f`）；真机验证留 T-M2-16 |
| T-M2-18 | `image/` Apple IPSW rootfs 实际组装（DMG/APFS 提取、PAC 适配、HFS+ 载荷注入→可启动 rootfs） | done | T-M2-04, ADR-0006, T-M2-10（按需） | pinned QEMU VM 工具链 + AEA/APFS 提取、PAC 改写/ldid 重签、firstboot、HFS+ 载荷注入 + 真实 IPSW 构建产出 469G 稀疏镜像/manifest + host tests（已验收 `824d6f9`）；真机启动/AMFI 证据留 T-M2-16 |
| T-M2-19 | Userland 方案 B：macOS CI runner Xcode iPhoneOS SDK 构建环境与样例验证 | done | T-M2-10, 用户决策方案 B（2026-12-30） | `userland.yml` CI + Xcode SDK 构建框架 + arm64e 样例可执行/dylib + `ldid -Cadhoc` 签名/Mach-O 校验 + artifact（已验收 `a4a05e5`/`cfadcc2`，CI run `52605702062` 成功） |

### M2 Gate 追踪（ARCHITECTURE 第 10 节）

- [ ] USB ECM `ue0` ifnet/用户态网络路径（T-M2-17，ADR-0009 独立前置）
- [ ] UFS/HFS+ 读写与根卷挂载（T-M2-05 主机/CI/kernel CI 已通过，真机证据归 T-M2-16）
- [ ] PMIC 电量计/充电输入（T-M2-08，真机证据归 T-M2-16）
- [ ] display DSI/MDP + 上电/背光/亮度（T-M2-06，真机证据归 T-M2-16）
- [ ] touch GT9886 + 按键（T-M2-07，真机证据归 T-M2-16）
- [ ] `image/build_rootfs.py` 产出可启动 rootfs（T-M2-04 骨架 + T-M2-18 真实 IPSW 组装/`fsck.hfsplus -n` 已通过；真机挂载启动证据留 T-M2-14/T-M2-16）
- [ ] 最小 recovery 诊断载荷 init/网络/SSH（T-M1-15 → T-M2-01/02：主机/CI 载荷已验收，真机 overlay/SSH 验证留 T-M2-16）
- [ ] CPU 合成下 SpringBoard/Settings（T-M2-14 主机/CI 路径已验收；真机启动证据归 T-M2-16）
- [ ] runtime overlay 最小集（容器权限/early job/工具，T-M2-03/10/11/12/13）
- [ ] 普通重启进入主屏/锁屏、触控/按键可用、Settings 可打开、SSH/截图/摄像头证据归档、rootfs 校验通过、回退演练（T-M2-16，需用户确认）
- [ ] **前置**：M1 Gate（T-M1-16 RAM 冒烟）完成
