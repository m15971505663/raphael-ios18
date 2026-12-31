# AGENTS.md — raphael-ios18（从零重开发）

Redmi K20 Pro / K20 Pro 尊享版 / Mi 9T Pro（`raphael`，SM8150，Adreno 640，WCN3990）上的 iOS 18.7.8 + Heartwood `xnu-11215.81.4` 移植。**从零重开发项目。**

> **前提：旧仓 `../UniXNU-raphael-iOS18-K20Pro` 已废弃，其代码、补丁、脚本、rootfs 覆盖、镜像与产物不作为本仓输入。**
> 旧仓文档中的硬件参数与实验结论只可当作待复核线索；每一项必须从 Linux 驱动/设备树、Apple 文档/模板或真机复测重新取证并记录来源。

---

## 1. 开工必读

1. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)：**权威架构方案**（分层、目录、驱动模型、runtime、构建/发布、里程碑）。
2. [`docs/STATUS.md`](docs/STATUS.md)：当前阶段与待办。
3. [`docs/SUBSYSTEMS.md`](docs/SUBSYSTEMS.md)：子系统状态与证据索引。
4. [`docs/TASKS.md`](docs/TASKS.md)：任务看板与 M0 任务卡（执行会话按任务 ID 读取）。
5. `boards/raphael/board.toml`、`boards/profiles/*.toml`、`kernel/subsystems/*/manifest.toml`、`runtime/overlay.toml`：实际配置真相。

参考项目（只读参考，不在其中随意改动）：

| 项目 | 用途 |
| --- | --- |
| `../onepluspad-2pro-macos` | 工程方法/目录形态/`tools/xnu-tree`/模块化驱动 + `module.json` + host tests/board.toml/构建门禁 |
| `../UniXNU-sheng` | 板级 manifest + porting 记录/固定源 pin/固件 manifest/组件边界 |
| `../hackios-raphael` | raphael iOS 16.5 已验证的驱动实现思路与硬件事实（重写时参考） |
| `../hackios-xnu-kernel`、`../ios-raphael` | 单变量实验方法、证据链、寄存器级硬件事实 |
| `../UniXNU-raphael-iOS18-K20Pro` | **已废弃**；仅历史硬件线索，不复制代码/补丁/脚本/产物 |

---

## 2. 目标目录与本仓职责

```
boards/raphael/board.toml        硬件事实唯一来源（ADT/内存/分区/面板/触控/PMIC/USB/WiFi/BT/音频/相机/按键/传感器）
boards/profiles/                 daily / debug / recovery 启动参数
pins/                            XNU、自研引导链参考规范/测试基线、Linux 参考、工具链、Wi-Fi/GPU 参考来源、Apple 输入声明等 commit/hash 锁定
boot/                            adt 生成 / darwin 集成 / uefi 集成 / pack（Android boot v2）
kernel/                          xnu-tree 补丁系列（少量通用适配 + 外部模块链接 hook）与 subsystems manifest
drivers/                         common / soc/sm8150 / board/raphael / protocol（可移植逻辑）
userland/                        iOS 用户态组件（HAL、插件、工具）
runtime/                         overlay.toml + 声明式 rootfs 覆盖（build/install/verify/rollback）
image/                           IPSW → rootfs 基础镜像 / 首次启动
tools/                           build / xnu-tree / check / device / evidence / release
tests/                           主机测试
docs/、status/                   文档与生成状态
```

当前仓库处于 **M0 工程底座**阶段（全新空骨架，无历史代码）。所有新代码一律按 `docs/ARCHITECTURE.md` 的目标结构落位。

**分支策略**：`main` + 短生命周期特性分支；小步直接提交 `main` 或经 worktree 特性分支由主控合并（合入 `main` 前 `./tools/check` 必须通过）；不设长期 `dev` 分支。多会话并行开发使用独立 git worktree（默认位于仓库外 `../worktrees/<name>`，经 `tools/worktree add/check/remove` 管理，禁止强删脏 worktree 或未合并分支）：每个执行会话只做一个任务、只改本任务声明的文件与任务卡，**不直接改 `docs/TASKS.md` 状态/`docs/STATUS.md`/`docs/SUBSYSTEMS.md`**（由主控维护）；真机操作经 `tools/device` 全局文件锁（`/tmp/raphael-device.lock`）严格串行；`main` 合并与验收只由主控执行。旧迁移仓 `../UniXNU-raphael-next` 已加 `DEPRECATED.md` 并打 `archive-20261228` tag 归档（本地无远端）；旧主仓 `../UniXNU-raphael-iOS18-K20Pro` 保留作当前手机系统救砖来源。

---

## 3. 快速命令

```sh
# 当前真实入口：
./tools/check          # 静态规则/schema/敏感内容 + 并行主机测试（约 30–40s，--jobs/-j 可调，提交前必跑）
./tools/inputs         # 校验 gitignored 的私有输入与本机 lock 文件
./tools/preflight      # 主机工具链/QEMU/KVM/Docker/磁盘检查
./tools/worktree add|check|list|remove   # worktree 创建/私有输入只读共享/安全移除

# 目标统一入口（待实现，落地后使用）：
tools/xnu-tree sync|verify|export <dir>
tools/build preflight
tools/build kernel|drivers|boot|rootfs|runtime|release ...
tools/device state|preflight|ram-boot|smoke|logs|ssh|shot|overlay|flash-boot|reboot
```

> 没有实现的命令不要假称存在；按当前实际工具为准，必要时在文档/STATUS 标注“待实现”。

---

## 4. 工程硬规则（违反即重做）

1. **先根因与参照，再写代码**：写清差距、参照（Linux 驱动/DTS 文件+行号、Apple 行为、规格书条款、真机证据）和最小机制。禁止症状补偿层（无依据的重试/延迟/轮询/启发式/特例）。
2. **每个数字必须有出处**：延迟、超时、重试、阈值、限幅在代码/board.toml 标注来源；单次实测值需重复测量并记录条件。
3. **一条路径，无多余开关**：不新增无参照的 boot-arg/NVRAM key/调试文件/fallback 状态机。代码能读到的事实直接读；确定行为只实现一种；未知先取证。`daily` 禁止诊断/临时参数。
4. **单一事实来源**：硬件事实只在 `boards/raphael/board.toml`；共享辅助只在 `drivers/common/`；每个职责归其所有者模块；禁止复制常量、禁止同主题叠补丁、禁止在共享代码特例化单个设备。
5. **可移植逻辑与胶水分层**：协议/状态机/策略放 `drivers/protocol/`（或模块 `portable/`），可在 Linux 主机编译测试；内核胶水只做 MMIO/IOKit/ABI 翻译与事件投递。
6. **测试必须能失败**：新测试注明能抓到的缺陷；断言配置自身不算测试。硬件结论用日志/寄存器/截图/摄像头证据记录。
7. **无死代码、无补丁叠补丁、无旧版本兼容代码**：不留注释代码/`#if 0`/预留 switch/调试打印；改原补丁而不是叠新补丁；不做旧版本文件/格式迁移。
8. **不放宽检查**：不删/弱化校验、测试、断言、编译警告、安全策略；不改 hash 而不改输入；安全/权限/隔离边界改动单独立项。
9. **不引入来源不明的预编译二进制**：GPU 后端/用户态 dylib/工具优先从源码构建并锁定来源；无法溯源的二进制不进 release。
10. **禁止复用旧仓代码/补丁/脚本/rootfs 覆盖/镜像**：不复制、不 import、不调用旧仓脚本；仅可查阅其硬件数字线索并重新取证。

---

## 5. 内核与驱动开发规则

- **XNU 改动**：通过 `tools/xnu-tree` 在 pin 住的 `xnu-11215.81.4` + `darwin-xnu-build` 固定基线上做 Git 提交，再由 `export` 生成 `kernel/patches/<version>/<area>/` 系列；应用失败即中止，禁止 fuzz/skip/手工行号补丁/`stage-*.sh`。
- **最小树内补丁**：树内只保留通用适配、必要 hook 与模块链接 hook；业务驱动进 `drivers/` 外部模块。
- **驱动模块**：每个模块目录含 `module.json`（源码、依赖、导出头、测试、子系统）、源码、README、tests；模块间只通过 `drivers/common/include/` 或公开头文件交互；不直接写别人负责的寄存器。
- **命名**：SM8150 公共模块用 `Sm8150*`/`sm8150_*`；raphael 板级模块用 `Raphael*`/`raphael_*`；Apple 系统按名字查找的接口（如 `AppleSmartBattery`）保持 Apple 名。
- **子系统 manifest**（`kernel/subsystems/<name>/manifest.toml`）登记：状态、依赖、模块、主机测试、device smoke、boot-args（`kind/default/owner/source`）、证据引用、限制、`next_action`。依赖图无环；boot-arg 全局唯一且登记。
- **导入上游代码**：保留作者/许可/提交，记录 `Origin:`/`ORIGIN.toml`；本地修改分提交；`,license`/SPDX 完整。
- **电源/重启/关机语义只归 `platform`**；显示/触控归 `display`/`touch`；GPU 归 `gpu`；Wi-Fi/蓝牙/音频/相机/蜂窝/传感器各归其子系统。

---

## 6. Rootfs / runtime 规则

- 底包 rootfs 由 `image/` 构建且**不可变**；所有系统改动只通过 `runtime/overlay.toml` 声明（`file-replace`/`symlink`/`service-policy`/`plist-edit`/`firmware-stage`）。
- **禁止在手机上做未登记的手工修改**；发现未登记改动先纳入 overlay 并用 verify 对齐。
- 安装事务：写前备份到 `/private/var/tmp/raphael-overlay-backup/<ver>/` → 临时文件 → `rm` 目标 → 写入 → 回读 sha256 校验；失败自动回滚；记录 `applied.json`。
- 所有可执行文件必须 `ldid -Cadhoc` 并使用正确 entitlements；HFS+ 必须先 `rm` 再写以避开签名缓存。
- 脚本/服务幂等、日志轻量；early fix 用早启 job + 按需修复工具，不长期驻留大进程。
- 固件/私有文件不入库：只通过 `boards/raphael/firmware.toml` 规则 + 本机 `firmware.lock.toml` 校验复制，manifest 只记哈希/组名。
- `boards/raphael/{device,firmware}.lock.toml` 与 `inputs/` 已 gitignore，不提交真实 MAC、序列号、固件、IPSW、ADT 模板。

---

## 7. 验证、提交与设备操作

### 提交前

- 运行 `./tools/check`；改动涉及的 portable/模块主机测试全通过。
- 内核/驱动改动：`xnu-tree verify` 可复现 + CI 编译通过；rootfs 改动：overlay build/verify 通过。
- 提交说明：`area: summary`（≤80 字符），正文写动机、参考/来源、验证命令与结果、未测项。
- 高风险改动前运行/记录基线；新测试必须在旧代码或合理错误上失败。

### 验证分层（未过前层不进下一层）

L0 `tools/check` 校验 → L1 主机测试 → L2 `xnu-tree verify` → L3 内核/驱动编译链接（macOS CI）→ L4 boot/runtime/rootfs 构建与哈希 → L5 RAM 启动冒烟 + 证据 → L6 持久刷入/覆盖层安装 + 复核/回退。

### 设备规则

- **设备串行靠锁强制**：`tools/device` 的触机/占用通道子命令（`preflight`/`ram-boot`/`logs`/`ssh`/`shot`/`reboot`/`smoke --via-ssh`/`overlay --via ssh`）自动获取跨 worktree 排他文件锁（默认 `/tmp/raphael-device.lock`，`--device-lock` 或 `RAPHAEL_DEVICE_LOCK_PATH` 覆盖；`--wait-lock <秒>` 可指定有界等待，默认 0 立即失败并报持有者 pid）；多 Agent 场景下**禁止绕过 `tools/device` 直接裸跑 `fastboot boot`/`fastboot flash` 或手写临时脚本同时占用手机/UDP 5140**（手动救砖除外）。写闪存仍需用户显式确认。
- **默认只做只读采集与 RAM 启动**（`tools/device state/preflight/ram-boot/smoke`）；任何写手机闪存的操作必须先获得用户明确确认。
- 优先 `fastboot boot` 临时启动验证；持久刷 `boot` / 安装 overlay 前必须有：可用回退镜像、关键分区备份引用、发布 manifest、用户确认。
- 强制禁止：`fastboot oem lock`、`fastboot fetch`；`fastboot getvar all` 重定向到文件不要接管道；命令挂死杀 fastboot 进程并让用户长按电源+音量下 10–15 s 重进 fastboot。
- 禁止运行含作者硬编码口令/路径的脚本（如旧仓 `wifi-test-run.sh`、`capfast.py`）；用自己的公钥与清理后的工具。
- 观测：USB CDC-ECM（主机 `192.168.7.1` / 手机 `192.168.7.2`）+ UDP 5140 内核日志 + SSH；Wi-Fi SSH 可作回退；截图在 GPU 直拷模式下可能读旧缓冲，视觉以摄像头抓帧为准；摄像头默认不常驻。
- 设备实验：一次只改一个变量；先写假设、预期判决、回退镜像、停止条件；失败按 `k20pro-raphael-unbrick` 流程处理，不连续盲刷。
- 证据归档到 `调试记录/<YYYY-MM-DD>-<topic>/`：`README.md/结论.md`、`commands.txt`（脱敏）、`camera/`、`screenshots/`、`logs/`、`evidence.json`；大文件不进 git。

---

## 8. 安全红线

- 不提交/不外传：Apple IPSW/rootfs/ADT/私有头、Qualcomm/厂商固件、NV/校准、备份镜像、SSH 私钥/口令、真实 MAC/序列号、设备标识、会话日志/个人路径。
- `备份/`、`刷机/`、`调试记录/` 为工作区本机资料；`备份/` 只读不可覆盖删除。
- 不启用默认地域 IP 屏蔽（geoblock 不进入新内核默认路径）。
- 研究设备无 Secure Enclave、AMFI/Sandbox 放宽；不存放真实敏感数据、不作支付主环境。
- 仅自有设备、合法来源固件；禁止传播 Apple 私有镜像。
- 详细工作区安全红线见根目录 `AGENTS.md`。

---

## 9. 当前重点与去向

- 当前阶段：**M0 工程底座**（见 `docs/ARCHITECTURE.md` 第 10 节；任务拆分与派发以 [`docs/TASKS.md`](docs/TASKS.md) 为准）。优先顺序：
  1. 文档口径同步/`VERSION`、`pins/*.toml` 源锁定、`boards/raphael/board.toml` 最小 schema 与来源；
  2. `tools/xnu-tree`、`tools/fetch-inputs`、`tools/build` preflight + runtime 骨架；
  3. macOS CI 编出 vanilla XNU + 最小外部模块链接验证；
  4. `boot/adt`、`boot/pack` 最小生成/打包与测试；
  5. 进入 M1 引导/内核地基（CPU/PSCI、platform、UFS、USB 日志/SSH、ADT、boot v2）。
- 未明确的硬件事实先查：`../onepluspad-2pro-macos`/`../UniXNU-sheng` 的工程写法；`../hackios-raphael`、`../ios-raphael` 的 raphael 硬件细节；`boards/raphael/board.toml` 与 `docs/ARCHITECTURE.md` 的引用规则。
- 每轮结束更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`（或其生成源）与 `调试记录/` 证据；不要只留在会话记忆里。
