# ADR-0009: Recovery 诊断载荷 ABI、payload 契约与构建链

- 状态：已采纳（推荐方案；2026-12-29，T-M2-01；运行时前置阻塞见第 6 节，
  不阻塞 T-M2-02 的主机侧契约/载荷构建与测试）
- 对应：`docs/ARCHITECTURE.md` ADR-019、M1→M2 里程碑（`docs/TASKS.md`
  T-M1-15 由 T-M2-01/T-M2-02 接续）
- 契约文档：[`boot/recovery/README.md`](../../boot/recovery/README.md)
- 契约头文件：[`boot/common/include/raphael_recovery_payload.h`](../../boot/common/include/raphael_recovery_payload.h)
- 关联任务：T-M2-01（本 ADR/契约）、T-M2-02（载荷构建实现）、T-M2-10
  （用户态工具链 pin）、T-M2-14（rootfs/用户态启动）、T-M2-16（真机证据）

## 1. 背景与问题

原 `T-M1-15`（M1 最小 recovery 诊断载荷：init/网络/SSH）因目标运行 ABI
与启动注入路径未定义、缺少可溯源的 sshd 构建链而延期到 M2（`docs/TASKS.md`
T-M1-15）。当前仓库已验收的事实基线：

- **引导链**：`boot/device` 产出 Android boot v0 镜像，`kernel` 段是内嵌
  自研链 + stage0 payload + ADT + XNU 切片的 gzip arm64 Image；`ramdisk`
  段只是固定标记，不承载用户态载荷（`boot/device/README.md:83-136`）。
  `boot/menu` 选择 profile，`boot/darwin` 用 profile 生成 bootargs 跳 XNU；
  `boards/profiles/recovery.toml:1-6` 当前 `bootargs = []`。
- **根卷**：XNU 树内补丁把 `userdata` HFS+ 只读挂载（
  `kernel/patches/xnu-11215.81.4/core/0003-bind-read-only-ufs-root-to-hfs-mount.patch`；
  `kernel/subsystems/storage/manifest.toml:19-23` 明确所有写返回
  `WRITE_PROTECTED/EROFS`，无写回调/回滚 journal）。
- **USB/网络**：T-M1-26 提供 DWC3 device + HS PHY + CDC-ECM 原始帧传输与
  内核日志 UDP 5140 sink（`drivers/soc/sm8150/usb/include/sm8150_usb_glue.h:28-29,129`；
  `sm8150_usb_xfer.h:238-239,267-269,298-314`；
  `drivers/soc/sm8150/usb/src/sm8150_usb_xnu_glue.c:258-297`），但**没有
  BSD `ifnet` 接口、没有 `ue0`、没有 TCP/IP 到用户态的路径**
  （`kernel/subsystems/usb/manifest.toml:19-25` 明确 SSH server 延后）。
- **XNU 既有启动/网络能力**（pinned `xnu-11215.81.4` commit
  `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`）：`bsd_init` 挂根后进入
  `bsdinit_task`，再调用 `load_init_program()` 尝试 `/sbin/launchd`，失败
  panic（`bsd/kern/bsd_init.c:1049-1105`；`bsd/kern/kern_exec.c:7170-7177,7210-7266`）；
  `kern.bootargs` 经 sysctl 可读（`bsd/kern/kern_sysctl.c:2206-2220`）；
  XNU 已含 `inet`/`ifnet`/`dlil` KPI（`config/MASTER.arm64:36-38`；
  `bsd/net/kpi_interface.c:181,1342-1356`；`bsd/net/dlil.c:3543-3560,6551`；
  `bsd/net/ether_inet_pr_module.c:560-583`）；ramdisk 根支持受
  `CONFIG_MEMDEV_INSECURE` 与 `rd=md0` 约束（`bsd/dev/memdev.c:112,483-543`；
  `bsd/kern/bsd_init.c:446-464`），本仓未启用/验证。
- **工具链**：`pins/tooling.toml` 只有 ldid `v2.1.5-procursus8`、Python 依赖
  与主机基线；`pins/xnu.toml [runner]` 是 macOS kernel CI 的 Xcode 16.2
  内核构建环境；**没有** iOS/Darwin 用户态 SDK/libSystem/dyld/ld64 构建链
  （`docs/TASKS.md` T-M1-15 阻塞事实、T-M2-10 待做）。
- **观测通道**：USB CDC-ECM `ue0` 主机 `192.168.7.1`/手机 `192.168.7.2`，
  UDP 5140 内核日志（`boards/raphael/board.toml:395-399`；
  `docs/ARCHITECTURE.md:479-484`）；SSH 仅自己的公钥，USB 优先（同文件
  481 行）。

任务目标：为 recovery 诊断载荷给出可执行、可测试的 ABI/格式/注入/网络/
SSH 构建链约定，输出确定性载荷包与 manifest，且不依赖真机、不做持久写入。

## 2. 候选路径比较

| 维度 | A. XNU/Darwin 最小用户态载荷（推荐） | B. 独立 Linux initramfs + Linux 内核 | C. 独立 freestanding 裸机载荷 | D. XNU 内核内诊断 SSH 服务 |
| --- | --- | --- | --- | --- |
| 目标 ABI/格式 | Darwin arm64 Mach-O 用户态 + 确定性 USTAR 载荷包/JSON manifest | aarch64 Linux 静态 ELF + gzip cpio/USTAR initramfs | aarch64-none-elf ELF | XNU 外部内核模块链接进 kernel.macho |
| 构建工具链 | 需 T-M2-10 固定 Darwin 工具链/头文件/链接/签名链（当前缺）；ldid 已有 pin | 需 clang/lld + 固定 musl/BusyBox/Dropbear pin（当前无）；且需 Linux 内核交叉编译、配置、DTS | 现有 clang/ld.lld 可编 freestanding，但无 libc/SSH | 现有 macOS kernel CI 可编，但需新内核 API |
| 签名/entitlements | `ldid -Cadhoc` + 最小 entitlements；真机 AMFI 行为待 T-M2-16 验证 | 无 iOS 签名要求；但需管理独立内核/文件系统信任边界 | 无 OS 隔离/签名；无进程权限模型 | 链接进内核无 AMFI 边界，错误可 panic |
| 装载/交接/注入 | 不改 boot/；payload 经 runtime overlay 注入 rootfs（待 T-M2-03/05/13），XNU 既有 `/sbin/launchd` 启动 LaunchDaemon；无需改 boot image | 需新引导目标/DarwinLoader 之外的 arm64 Linux Image 启动路径、DTB/ramdisk 传递，偏离 ADR-0003 自研 XNU 链；SM8150/raphael 主line 支持未取证 | 需新加载目标或改造 boot/device；需自写 USB/存储驱动 | 保持 XNU 启动路径，但要新增内核 ifnet/TCP/SSH 或直接操作端点 |
| 与自研引导链/ADT 兼容 | 直接兼容：沿用 boot/device/boot_args/ADT/根卷/USB | 不兼容现有 ADT/XNU boot_args 交付；需第二条引导链与独立 DTB/内核 | 不兼容现有 XNU 链，需独立内存/驱动 | 兼容引导/ADT，但把用户态服务塞进内核 |
| USB ECM 网络/SSH 可行性 | BSD socket + Dropbear 可复用，但必须先补一个 `ue0` ifnet 桥（XNU 有 dlil/KPI，现有 xfer 有 rx/tx 回调） | Linux DWC3 ECM + BusyBox/Dropbear 现成，但先要有可启动 Linux 内核和 raphael DTS/驱动 bring-up（巨大未立项工作） | 需自写 TCP/IP、SSH 协议/密码学、进程/PTY、日志，重复造轮子 | 需内核 socket/密码学/SSH 状态机；无 pin 的 in-kernel SSH，攻击面最大 |
| 安全边界 | 仅 USB ECM 上公钥免密、无转发、无密码；用户态隔离；密钥仅本机输入 | 独立 OS 需重新建立设备/网络/密钥与回滚边界，重复驱动风险 | 无隔离/无审计/无权限模型，不适合 SSH | 内核态认证/会话漏洞可直接影响系统，违背模块边界 |
| 工作量/风险 | 中：host 构建/契约可立即做；运行时受 T-M2-10/ifnet/overlay/launchd 前置阻塞 | 很高：Linux 内核/SM8150 bring-up/DTS/构建链全新线，且与当前 XNU/iOS 主线分叉 | 很高：协议/密码学/驱动全重写 | 很高且不安全：内核内 SSH/TCP 实现与维护不可取 |
| 结论 | **采用**（XNU/Darwin 路线，分阶段解阻） | 不采用（备选需用户另立 ADR/任务） | 不采用 | 不采用 |

比较依据：上节 XNU 能力/缺口的 pinned 行号、`boot/device/README.md:227-243`
（真机加载/内存证据仍待 T-M1-16）、`kernel/subsystems/usb/manifest.toml:19-25`、
`pins/tooling.toml:10-22`/`pins/xnu.toml:54-66`（无用户态工具链）、
`docs/ARCHITECTURE.md:524-525`（XNU/iOS 主线与 M1/M2 Gate）。

## 3. 决策

采用**路径 A：XNU/Darwin 最小用户态 recovery 诊断载荷**。完整细节见
[`boot/recovery/README.md`](../../boot/recovery/README.md)，要点：

1. **目标 ABI 与二进制格式**：Darwin 64 位小端 AArch64 Mach-O 用户态
   可执行文件（`MH_EXECUTE`、`CPU_TYPE_ARM64`、iOS 18.7.8 用户态 ABI）；
   首阶段不要求 arm64e/PAC（T-M2-10/T-M2-16 复核）。载荷外层是确定性
   USTAR tar + JSON manifest（`schema_version=1`、`contract_version=1`），
   输出只写 gitignored `artifacts/recovery/<version>/`。可执行文件必须从
   源码构建，使用 `pins/tooling.toml [ldid]` 固定 ldid 做 `-Cadhoc` 签名
   并记录最小 entitlements；禁止来源不明的预编译二进制/旧仓产物。
2. **载荷装载/交接路径**：阶段一不改 `boot/device` 或 boot image 布局；
   `ramdisk` 段仍是固定标记，不选 `rd=md0`/memdev（需
   `CONFIG_MEMDEV_INSECURE`，`bsd/dev/memdev.c:112,483-543` 未启用/未验证）。
   payload 作为 rootfs 覆盖包经 `runtime/overlay.toml` 安装
   （T-M2-03/T-M2-13；依赖 T-M2-05 读写根卷），在
   `kernel/subsystems/storage/manifest.toml:19-23` 的只读限制解除后生效。
3. **init/启动入口**：保持 XNU PID 1 `/sbin/launchd`（pinned
   `bsd/kern/kern_exec.c:7170-7177,7210-7266`），通过
   `System/Library/LaunchDaemons/org.raphael.recovery.plist` 启动
   `/usr/local/libexec/raphael-recovery/init`。init 读取
   `sysctl kern.bootargs`（pinned `bsd/kern/kern_sysctl.c:2206-2220`），仅当
   含已登记 boot-arg `raphael_recovery=1` 时配置网络并启动 sshd；否则以 0
   退出。该 marker 的登记（`core-kernel` manifest + `recovery.toml`）是
   第 6 节前置阻塞，T-M2-01 不改 profile/manifest。
4. **USB ECM 网络最小配置**：接口 `ue0`，设备 `192.168.7.2/24`，默认路由
   `192.168.7.1`，DNS `192.168.7.1`（主机端点；不硬编码公网 DNS）；内核
   日志 UDP 5140 保持 `192.168.7.2 -> 192.168.7.1:5140`。常量唯一来源为
   `boards/raphael/board.toml:395-399` + `docs/ARCHITECTURE.md:482` +
   契约头 `boot/common/include/raphael_recovery_payload.h`，实现读取
   board 并交叉校验，禁止复制常量。注意现有 T-M1-26 只有原始 ECM 端点，
   **必须新增 `ue0` BSD ifnet 桥**（XNU KPI 见 `bsd/net/kpi_interface.c:181,1342-1356`、
   `bsd/net/dlil.c:3543-3560,6551`；现有 `rx_callback`/`tx_ecm` 见
   `sm8150_usb_xfer.h:238-239,267-269,298-314`）才可用 BSD socket/Dropbear；
   该桥不在 T-M2-02 载荷构建范围内，需单独立项。
5. **日志/SSH 通道**：保留 UDP 5140 内核日志；用户态 recovery 日志写
   `/private/var/log/raphael-recovery/`（轻量有界、无密钥）。SSH 采用
   Dropbear 2024.86 仅公钥认证（`ssh-ed25519`）、端口 22、禁用密码与端口
   转发；主机密钥运行时生成于 `/private/var/tmp/raphael-recovery/`，不入
   仓库/payload；授权公钥安装到 `/private/var/root/.ssh/authorized_keys`
   （0600，root 家目录待 T-M2-04/T-M2-16 复核）。
6. **公钥/私钥输入约定**：授权公钥只来自 gitignored 本机输入
   （默认 `inputs/recovery/authorized_keys` 或 `--authorized-keys` 显式路径），
   构建校验必须存在、非空、仅 `ssh-ed25519`、拒绝私钥标记/tracked 路径；
   公钥内容不进仓库/日志，manifest 只记数量/类型/SHA-256；用户私钥永不
   被构建读取，客户端继续用 `tools/device ssh` 的 CLI/环境
   `RAPHAEL_DEVICE_SSH_IDENTITY`（`docs/HOST-SETUP.md` 第 6 节）。
7. **sshd 上游来源/pin/许可/构建方式**：Dropbear 2024.86，已核验并写入
   `pins/tooling.toml [dropbear]`：tag `DROPBEAR_2024.86`、commit
   `155639d40113a8ffc61aff3078e49f6e20090481`、codeload tar.gz SHA-256
   `d16285f0233a2400a84affa0235e34a71c660908079c639fdef889c2e90c9f5f`
   （2,838,980 B）、许可 MIT-style + public domain (LibTomCrypt/LibTomMath)
   + BSD-2-Clause/OpenSSH/PuTTY 组件。只从源码构建（`PROGRAMS="dropbear"`，
   server-only，关闭密码认证/X11/agent/端口转发，使用归档内
   libtomcrypt/libtommath），源码不入库；本地补丁需记录 `Origin:`/许可/
   哈希；无预编译二进制。
8. **失败与回退语义**：构建期缺 pin/工具链/作者公钥、非法输入、私有内容、
   路径穿越一律非零失败且不产生半成品/原子输出；运行期 init 幂等、单一路径，
   配置失败明确记录并非零退出，不无限重试/不退回密码/不切换网络/不写持久
   分区；recovery 载荷失败不阻止正常启动持久 `boot`，回退沿用现有正常启动/
   `fastboot boot` RAM 验证与主机回退索引流程（`docs/ARCHITECTURE.md` 7.3/9）。
9. **验证分层**：L0 `./tools/check`（ADR/契约/头文件/pin 一致性、敏感内容，
   新增 `tests/test_recovery_contract.py`）；L1 T-M2-02 载荷构建/配置/密钥/
   manifest host tests（含 mutation）；L2/L3 若后续涉 XNU 补丁/ifnet 模块的
   `xnu-tree verify`/kernel CI；L4 产物确定性/签名/manifest 哈希；L5 真机
   RAM 启动 recovery 镜像，经 UDP 5140 + USB ECM SSH 验证并归档 T-M2-16；
   L6 持久写入必须用户明确确认 + 回退镜像/备份/发布 manifest。

## 4. 契约与头文件

- `boot/common/include/raphael_recovery_payload.h`：freestanding C11 契约头
  草案，冻结 contract version、目标 ABI/format 标识、`ue0`/IP/前缀/路由/DNS/
  UDP/SSH 端口、profile marker、payload 安装路径/运行时/日志路径与静态断言；
  不写实现代码，不改变已验收 `raphael_boot_contract.h`。
- `boot/recovery/README.md`：T-M2-02 可直接实现的完整契约：payload 文件树、
  manifest schema 与校验规则、装载/启动/门控、网络/DNS、日志/SSH、密钥
  输入、Dropbear pin/许可/构建、失败/回退、验证矩阵、阻塞项与实施边界。

## 5. 后果

- 保持 XNU/iOS 单一主线与 ADR-0003 自研引导链，不在 M2 引入第二 OS/内核
  或内核态 SSH；现有 boot/device/ADT/USB/UDP 5140 资产完全复用。
- T-M2-02 可以立即在主机侧实现确定性载荷包/manifest/配置/密钥校验与
  host tests，不会因缺真机或工具链编造二进制；工具链/ifnet/overlay/
  launchd 集成缺口被显式暴露为阻塞，避免“假通过”。
- 代价：真实 SSH 可用性延后到 T-M2-10/T-M2-05/T-M2-03/T-M2-13/T-M2-14
  及新增 USB ECM `ifnet` 桥之后，最终由 T-M2-16 真机验证；这比独立 Linux
  initramfs 仍是更小且与主线一致的路径。

## 6. 前置阻塞与所需决策（不臆造）

| # | 阻塞事实（证据） | 所需决策/后续 |
| --- | --- | --- |
| 1 | 缺 Darwin 用户态工具链/SDK/链接/签名链：`pins/tooling.toml:10-22` 仅 ldid/Python；`pins/xnu.toml:54-66` 是 macOS 内核 CI；`docs/TASKS.md` T-M1-15 阻塞事实/T-M2-10 未做 | T-M2-10 固定开源可复现工具链/头文件/签名流程（私有 SDK 仅 gitignored 本机输入，或合规替代/阻塞报告）；在此之前 T-M2-02 构建含 Mach-O 可执行文件必须明确失败，只允许多配置/契约/确定性 bundle 测试，不伪造二进制 |
| 2 | 无 USB ECM BSD `ifnet` `ue0` 桥：`sm8150_usb_glue.h:28-29,129`、`sm8150_usb_xfer.h:238-239,267-269,298-314`、`kernel/subsystems/usb/manifest.toml:23`；XNU KPI 已具备（`config/MASTER.arm64:36-38`、`bsd/net/kpi_interface.c:181,1342-1356`、`bsd/net/dlil.c:3543-3560,6551`） | 主控拆分独立任务实现 `ue0` ifnet 桥（TX/RX、MTU/过滤、运行时 MAC/失败计数）并在 T-M2-16 前验收；T-M2-02 不实现内核驱动 |
| 3 | 注入/启动前置未落地：只读 HFS+（`kernel/subsystems/storage/manifest.toml:19-23`）、overlay 引擎最小集未做（T-M2-03/13）、rootfs/launchd 用户态启动未做（T-M2-14）、`boards/profiles/recovery.toml:1-6` 无 `raphael_recovery=1` 登记 | 确认采用“overlay + launchd job + 已登记 profile marker”路线；后续任务注册该 boot-arg（core-kernel manifest + recovery.toml）并落地 overlay/launchd；若改直接 init hook 另立 ADR/内核补丁。T-M2-01 不改 profile/manifest/boot/ |
| 4 | 签名/AMFI/entitlements 与 Dropbear Darwin/iOS 构建未真机验证：T-M1-25 研究根跳过 `IOSecureBSDRoot`（patch 0003）；ldid 已有 pin；Dropbear 源 pin 已加但未编译/未验证 | T-M2-10/T-M2-16 验证 `ldid -Cadhoc` 标志、entitlements、arm64 二进制执行与 Dropbear 编译适配并记录；不宣称设备可用 |
| 5 | 可选独立恢复 OS 需求未决：若用户要求脱离 XNU/iOS 的 recovery（路径 B Linux initramfs） | 必须新立 ADR、固定 Linux 内核/构建链/DTB/boot 路径并单独立项；本 ADR 不采用、不预置代码/开关 |

## 7. T-M2-02 实施边界（据此可直接实现）

- **做**：在 `image/recovery/` 实现最小载荷构建（配置/脚本/init 源码、
  Dropbear pin 源构建、确定性 USTAR tar + manifest、公钥输入校验/无私有
  泄露、host tests/mutation、产物哈希记录 gitignored）；读取
  `boards/raphael/board.toml [usb]`/本契约/pins 并交叉校验；在工具链缺失
  时明确失败且不留半成品；如更新 `tools/fetch-inputs` 纳入 Dropbear pin
  校验则同步测试并说明；更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`。
- **不做**：不改 `boot/`（含 `boot/device`/`raphael_boot_contract.h`/
  `raphael_recovery_payload.h` 已冻结语义，除非主控另行决策）、不改
  `docs/TASKS.md`、不改 `boards/raphael/board.toml` 真机事实；不实现
  kernel ifnet/补丁（单独任务）、不实现 T-M2-10 工具链 pin、不实现
  overlay 安装引擎（T-M2-03/13）、rootfs 构建（T-M2-04）、launchd 启动
  （T-M2-14）；不接触设备/不写闪存；不复制/引用旧仓；不提交私有输入/
  密钥/真实设备标识/第三方源码/预编译二进制。若范围过大立即停下报告主控
  拆卡。

## 8. 来源索引

- 引导/内核现状：`boot/device/README.md:83-136,227-243`、`boot/README.md`、
  `boot/common/include/raphael_boot_contract.h`、`docs/TASKS.md` T-M1-15/
  T-M2-01/T-M2-02/T-M2-10/T-M2-14/T-M2-16、`boards/profiles/recovery.toml:1-6`。
- pinned XNU `xnu-11215.81.4` commit
  `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`（`pins/xnu.toml:12-21`）：
  `bsd/kern/bsd_init.c:446-464,884-940,1049-1105`；
  `bsd/kern/kern_exec.c:7170-7177,7210-7266`；
  `bsd/kern/kern_sysctl.c:2206-2220`；
  `bsd/dev/memdev.c:112,483-543`；
  `config/MASTER.arm64:36-38`、`config/MASTER.arm64.iPhoneOS:39-41`；
  `bsd/net/kpi_interface.c:181,1342-1356`；
  `bsd/net/dlil.c:3543-3560,6551`；
  `bsd/net/ether_inet_pr_module.c:560-583`；
  `bsd/net/if_fake.c:3610-3725`。
- 仓库模块/补丁/板级事实：
  `boards/raphael/board.toml:395-399`；
  `docs/ARCHITECTURE.md:479-484,524-525`；
  `drivers/soc/sm8150/usb/include/sm8150_usb_glue.h:28-29,129`；
  `drivers/soc/sm8150/usb/include/sm8150_usb_xfer.h:238-239,267-269,298-314`；
  `drivers/soc/sm8150/usb/src/sm8150_usb_xnu_glue.c:258-297`；
  `kernel/subsystems/usb/manifest.toml:19-25`；
  `kernel/subsystems/storage/manifest.toml:19-23`；
  `kernel/patches/xnu-11215.81.4/core/0003-bind-read-only-ufs-root-to-hfs-mount.patch`、
  `0004-start-usb-glue-before-root-mount.patch`（T-M1-30 由 after-root-mount 更新）；
  `pins/tooling.toml:10-22`（ldid）、`pins/tooling.toml:24-40`（dropbear）；
  `pins/xnu.toml:54-66`（runner）。
- Dropbear 2024.86（`pins/tooling.toml [dropbear]`，tag `DROPBEAR_2024.86`
  commit `155639d40113a8ffc61aff3078e49f6e20090481`）：归档内 `LICENSE`、
  `src/sysoptions.h:7`、`src/svr-authpubkey.c:463-472,528-564`、
  `manpages/dropbear.8:29-58,127,171-186`。
- 工作区宿主约定：`docs/HOST-SETUP.md` 第 6 节（`tools/device` SSH 身份
  CLI/环境，无硬编码私钥路径）、`tools/inputs`/`tools/check` 私有输入规则。
