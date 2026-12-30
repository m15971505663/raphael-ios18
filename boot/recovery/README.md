# boot/recovery — Recovery 诊断载荷契约（T-M2-01）

本目录是 T-M2-01 产出的**契约文档与契约头文件引用**，不是实现代码。决策与
候选方案比较见 [`docs/adr/0009-recovery-payload-abi.md`](../../docs/adr/0009-recovery-payload-abi.md)；
共享常量头文件为 [`boot/common/include/raphael_recovery_payload.h`](../common/include/raphael_recovery_payload.h)。
最小载荷构建实现归 `image/recovery/`（T-M2-02；原 T-M1-15），本任务不改
`boot/` 已验收实现、不改 `boot/device/` 布局、不改 `docs/TASKS.md` 状态。

> 当前 T-M2-01 交付的是可实现的 ABI/格式/注入/网络/SSH/密钥约定与明确阻塞项；
> 运行时依赖（Darwin 用户态工具链、USB ECM BSD `ifnet` 桥、rootfs 写挂载/
> overlay/launchd 启动、代码签名真机验证）尚未在本任务实现，详见第 9 节。

---

## 1. 决策摘要（ADR-0009）

- **目标路径**：XNU/Darwin 最小用户态 recovery 诊断载荷（路径 A），不引入
  独立 Linux 内核/initramfs，不做 freestanding 裸机 SSH，不在 XNU 内核内实现
  SSH/密码学。
- **目标 ABI**：Darwin 64 位小端 AArch64 Mach-O 用户态可执行文件
  （`MH_EXECUTE`，`CPU_TYPE_ARM64`，iOS 18.7.8 用户态 ABI）；首阶段不要求
  arm64e/PAC（arm64 二进制在 arm64e 内核上运行，最终由 T-M2-10 工具链
  与 T-M2-16 设备验证确认）。可执行文件必须从源码构建，使用 `pins/tooling.toml`
  固定的 `ldid` 做 `ldid -Cadhoc` 临时签名并记录最小 entitlements，禁止来源
  不明的预编译二进制。
- **外层载荷格式**：确定性 USTAR tar 载荷包 `raphael-recovery-<version>.tar`
  + 同目录确定性 `manifest.json`（`schema_version = 1`、
  `contract_version = 1`），输出只写 gitignored `artifacts/recovery/<version>/`；
  不生成 HFS+ 镜像、不写 `boot` 分区、不改设备闪存。
- **装载/交接路径**：阶段一不改 `boot/device/`：payload 不嵌入 boot image 的
  `kernel` 段，也不使用当前固定标记的 `ramdisk` 段；payload 作为 rootfs
  覆盖包经 `runtime/overlay.toml` 安装（T-M2-03/T-M2-13），在 T-M2-05 读写
  根卷与 T-M2-14 用户态启动路径落地后，由 XNU 既有 PID 1 `/sbin/launchd`
  加载 LaunchDaemon job 启动。恢复模式门控读取 `sysctl kern.bootargs`
  （pinned XNU `bsd/kern/kern_sysctl.c:2206-2220`），匹配已登记 boot-arg
  `raphael_recovery=1`。该 boot-arg 尚未登记（`boards/profiles/recovery.toml`
  的 `bootargs = []`），属于第 9 节阻塞项，不得在 T-M2-02 静默新增。
- **网络**：USB CDC-ECM 接口 `ue0`，设备 IPv4 `192.168.7.2/24`，默认路由
  `192.168.7.1`，DNS `192.168.7.1`；与 `boards/raphael/board.toml [usb]`
  的 `host_address`/`device_address`/`log_udp_port` 及
  `docs/ARCHITECTURE.md#8.2` 一致。无 DHCP 依赖、无 Wi-Fi 依赖、无 geoblock。
- **日志/SSH 通道**：保留既有无 SSH 内核日志通道 UDP
  `192.168.7.2 -> 192.168.7.1:5140`（T-M1-26）；用户态 recovery 日志写入
  `/private/var/log/raphael-recovery/`（轻量、有界、无密钥）；SSH 为
  Dropbear 2024.86 仅公钥认证（`ssh-ed25519`），端口 22，禁用密码登录与端口
  转发，主机密钥运行时生成、不入库。
- **密钥约定**：授权公钥只来自 gitignored 本机输入（默认
  `inputs/recovery/authorized_keys` 或显式 `--authorized-keys` 路径），构建
  失败即停且不产生半成品；授权公钥内容不进仓库/日志，manifest 只记数量与
  SHA-256 摘要；用户 SSH 私钥永不被构建读取/复制，客户端身份继续由
  `tools/device ssh` 的 CLI/环境变量（`RAPHAEL_DEVICE_SSH_IDENTITY`）提供。
- **sshd 上游**：Dropbear 2024.86，pinned 在 `pins/tooling.toml [dropbear]`
  （tag `DROPBEAR_2024.86`、commit
  `155639d40113a8ffc61aff3078e49f6e20090481`、codeload archive SHA-256
  `d16285f0233a2400a84affa0235e34a71c660908079c639fdef889c2e90c9f5f`、
  2,838,980 B、许可 MIT-style + public domain + BSD-2-Clause/OpenSSH/PuTTY
  组件）。只从 pin 源码构建，不复制源码入库，不引入预编译二进制；若需本地
  补丁，须在 `image/recovery/` 记录 `Origin:`/许可/补丁哈希并经源码构建。

---

## 2. 载荷包布局与 manifest 合同

### 2.1 构建输入/输出（T-M2-02 实现边界）

- 输入：
  - `boards/raphael/board.toml [usb]`（`host_address`、`device_address`、
    `log_udp_port`；来源 `docs/ARCHITECTURE.md#8.2` 与证据
    `evidence:2026-12-28-board-toml`）；
  - 本契约头文件与 `pins/tooling.toml [ldid]`/`[dropbear]`；
  - 本机公钥输入（`--authorized-keys <path>`，默认
    `inputs/recovery/authorized_keys`，必须位于 gitignored/仓库外路径）；
  - T-M2-10 固定的 Darwin 工具链/构建链（当前缺失，见第 9 节）。
- 输出（仅写 gitignored 路径，原子写入；失败不留下半成品）：
  - `artifacts/recovery/<version>/payload/`：待安装的文件树；
  - `artifacts/recovery/<version>/raphael-recovery-<version>.tar`：
    确定性 USTAR tar（路径排序、`mtime=0`、`uid=gid=0`、固定 mode、
    `uname/gname` 空，与 `runtime/build.py`/`boot/integrate.py` 的确定性
    tar 约定一致）；
  - `artifacts/recovery/<version>/manifest.json`：简化 schema 见 2.3。
- 构建在缺少 pinned Dropbear 源、工具链、授权公钥、非法输入或仓库内
  tracked 路径时必须以非零退出并清理输出；不得回退到系统已有二进制、
  prebuilt 或旧仓产物。

### 2.2 payload 文件树

所有路径相对根目录 `/`；payload 安装按 `runtime/overlay.toml` 声明逐项
安装，禁止在手机上手工改动。

| payload 路径 | 类型/模式 | 说明 |
| --- | --- | --- |
| `usr/local/libexec/raphael-recovery/init` | Mach-O arm64, 0755, root | recovery init：读取 bootargs 标记、配置 `ue0` 网络、启动 dropbear、记录轻量日志；见第 4 节 |
| `usr/local/libexec/raphael-recovery/dropbear` | Mach-O arm64, 0755, root | 由 Dropbear 2024.86 pin 源码构建的 server-only 二进制；见第 6 节 |
| `etc/raphael/recovery/network.conf` | 0644, root | 键值配置：`interface=ue0`、`ipv4=192.168.7.2`、`prefix=24`、`gateway=192.168.7.1`、`dns=192.168.7.1`、`log_udp_port=5140`、`ssh_port=22` |
| `private/var/root/.ssh/authorized_keys` | 0600, root | 仅含授权公钥行；由构建时本机输入生成；目标 root 家目录须在 T-M2-04/T-M2-16 以 rootfs `/etc/passwd` 证据复核，若不同则更新契约与测试 |
| `System/Library/LaunchDaemons/org.raphael.recovery.plist` | 0644, root | LaunchDaemon job：`ProgramArguments` 指向 `init`，`RunAtLoad=true`、`KeepAlive=false`、禁止 shell 字符串拼接；只含固定路径与日志路径 |
| `usr/local/libexec/raphael-recovery/ORIGIN.toml`（或等价元数据） | 0644 | Dropbear 源 pin/许可/本地补丁清单；不含密钥/私有路径 |

禁止项：任何 SSH 私钥/主机私钥、口令、真实 MAC/序列号、`inputs/` 私有
内容、绝对家目录路径、Apple 私有文件、旧仓产物或预编译二进制。

### 2.3 `manifest.json` 合同（schema_version = 1）

必需字段（确定性排序/无墙钟、无构建主机路径）：

| 字段 | 类型 | 约束/含义 |
| --- | --- | --- |
| `schema_version` | int | 固定 `1` |
| `contract_version` | int | 固定 `1`（等于头文件 `RAPHAEL_RECOVERY_PAYLOAD_CONTRACT_VERSION`） |
| `format` | string | 固定 `"ustar"`（对应头文件 `RAPHAEL_RECOVERY_PAYLOAD_FORMAT_USTAR`） |
| `target_abi` | string | 固定 `"darwin-macho-arm64"`（对应 `RAPHAEL_RECOVERY_TARGET_ABI_DARWIN_MACHO_ARM64`） |
| `target_platform` | string | `"ios-18.7.8"`（当前目标系统，来源 `docs/ARCHITECTURE.md` 标题） |
| `version` | string | 项目 `VERSION` 或构建 `--version`（非空、确定性） |
| `board` | object | `{ "path": "boards/raphael/board.toml", "sha256": "<64 hex>" }` |
| `network` | object | `{ "interface": "ue0", "device_ipv4": "192.168.7.2", "prefix_len": 24, "gateway_ipv4": "192.168.7.1", "dns_ipv4": "192.168.7.1" }` |
| `channels` | object | `{ "ssh_port": 22, "kernel_log_udp_port": 5140 }` |
| `files` | array | 每个 payload 文件 `{ "path": "<相对路径>", "size": int, "sha256": "<64 hex>", "mode": "<octal string>", "owner": "root:wheel" }`；按 path 排序，必须与 tar 内容逐一对应 |
| `authorized_keys` | object | `{ "present": true, "count": int, "sha256": "<64 hex>", "key_types": ["ssh-ed25519"] }`；**不得含公钥原文** |
| `sshd` | object | `{ "name": "dropbear", "version": "2024.86", "tag": "DROPBEAR_2024.86", "commit": "<40 hex>", "archive_sha256": "<64 hex>", "license": "<非空许可证摘要>" }` |
| `signing` | object | 每个可执行文件的 `ldid` 版本、flags（含 `-Cadhoc`）与 entitlements 文件 SHA-256；无签名/无工具链时构建失败而不是跳过 |
| `toolchain` | object | 固定工具链标识/版本/来源（T-M2-10 固定后填入；无工具链时不生成含二进制 payload 的 manifest） |
| `blockers` | array | 字符串列表；若产物是 host-side bundle-only 验证（不用于设备），必须明确列出未满足项，禁止伪装可启动 |

校验规则（host tests 必须可失败）：字段缺失/类型错误/未知 `format` 或
`target_abi`/哈希或尺寸与 tar 不一致/路径穿越或重复路径/`authorized_keys`
含密钥原文或私钥标记/`network` 与 `boards/raphael/board.toml [usb]` 或契约
头文件不一致/包含私有路径或真实 MAC/序列号 → 构建或校验失败。

---

## 3. 装载、交接与 init/启动入口

### 3.1 当前已验收链路（事实基线）

```text
ABL → boot/device (Android boot v0; gzip arm64 Image 内嵌链 + stage0 payload + ADT + XNU)
    → boot/menu 选择 profile（recovery 由一次性请求/默认/fallback 选择）
    → boot/darwin 生成 bootargs 与 XNU boot_args，跳 XNU
    → XNU bsd_init：挂载 userdata HFS+ 只读根卷（T-M1-25），启动 USB DWC3/ECM
      原始端点 + UDP 5140 内核日志（T-M1-26）
    → bsdinit_task → load_init_program()：尝试 /sbin/launchd（PID 1）
```

依据：
- `boot/device/README.md:83-136`：device boot image 的 flat Image 布局与
  当前 `ramdisk` 固定标记（不承载用户态载荷）；
- `kernel/patches/xnu-11215.81.4/core/0003-bind-read-only-ufs-root-to-hfs-mount.patch`
  与 `kernel/subsystems/storage/manifest.toml:19-23`：只读 HFS+ 根、无写
  callback；
- `kernel/patches/xnu-11215.81.4/core/0004-start-usb-glue-before-root-mount.patch`
  与 `drivers/soc/sm8150/usb/src/sm8150_usb_xnu_glue.c:258-297`：根挂载后
  启动 USB ECM 线程；
- pinned XNU `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`：
  `bsd/kern/bsd_init.c:1073-1101`（`bsdinit_task` → `load_init_program`）、
  `bsd/kern/kern_exec.c:7170-7177,7210-7266`（init 搜索路径 `/sbin/launchd`，
  失败则 panic）；
- `drivers/soc/sm8150/usb/include/sm8150_usb_glue.h:28-29,129`、
  `sm8150_usb_xfer.h:238-239,267-269,298-314` 与
  `kernel/subsystems/usb/manifest.toml:19-25`：现有 USB 只提供 DWC3/CDC-ECM
  原始帧传输与 UDP 5140 日志 sink，**没有 BSD `ifnet`/`ue0` 网络接口**。

### 3.2 本契约选定的装载/启动路径（阶段一，不改 boot/）

1. **载荷交付**：T-M2-02 产出 2.1 的确定性 tar + manifest；通过
   `runtime/overlay.toml` 的 `file-replace`/`service-policy` 条目安装到
   rootfs（T-M2-03/T-M2-13），依赖 T-M2-05 的根卷读写能力；不改
   `boot/device/` 的 boot image 布局或 ADT。
2. **PID 1**：保持 XNU 既有 `/sbin/launchd` 为 PID 1，不替换 Apple
   `launchd`、不修改 XNU `kern_exec.c` 的 init 搜索顺序。
3. **Recovery LaunchDaemon**：`System/Library/LaunchDaemons/org.raphael.recovery.plist`
   （`RunAtLoad`）执行 `/usr/local/libexec/raphael-recovery/init`。
4. **Profile 门控**：`init` 读取 `sysctl kern.bootargs`
   （pinned XNU `bsd/kern/kern_sysctl.c:2206-2220`）；仅当 bootargs 含已登记
   的 mark boot-arg `raphael_recovery=1` 时配置网络并启动 sshd；否则立即
   以 0 退出、不改动网络。`raphael_recovery` 的登记（`core-kernel`
   manifest `[[boot_args]]` + `boards/profiles/recovery.toml`）属于集成
   阻塞项（第 9 节），T-M2-01 未修改 profile/manifest；不得硬编码未登记开关。
5. **为何不把载荷放进 boot ramdisk / memdev**：当前 `boot/device` ramdisk
   是固定标记；XNU 的 `rd=md0` 内存盘根路径依赖
   `CONFIG_MEMDEV_INSECURE` 下的 `mdevinit`（pinned XNU
   `bsd/dev/memdev.c:112,483-543`）与 `rd=md0`（`bsd/kern/bsd_init.c:446-464`），
   该配置未在本仓内核启用/验证，且仍需 Mach-O 用户态工具链与 HFS+ 镜像
   构建；本任务明确不选该路线，若后续需要单独立项取证。

### 3.3 网络接口前置缺口（必须单列任务）

现有 T-M1-26 只有原始 CDC-ECM 端点，用户的 Dropbear 依赖 BSD socket，因此
**必须新增一个 XNU BSD `ifnet` 桥**，把 `ue0` 的发送路径接到
`sm8150_usb_xfer_tx_ecm`、接收路径从 rx callback 送入 XNU 网络栈：

- XNU KPI 已存在：`config/MASTER.arm64:36-38`（`inet` 等网络模块）、
  `bsd/net/kpi_interface.c:181,1342-1356`（`ifnet_allocate`/`ifnet_output`/
  `ifnet_output_raw`）、`bsd/net/dlil.c:3543-3560,6551`
  （`ifnet_input`/`dlil_output`）、`bsd/net/ether_inet_pr_module.c:560-583`
  （attach INET protocol）；参考实现形态见 `bsd/net/if_fake.c:3610-3725`；
- 现有 USB 可移植回调：`drivers/soc/sm8150/usb/include/sm8150_usb_xfer.h:238-239,267-269,298-314`
  （`sm8150_usb_xfer_rx_fn` / `sm8150_usb_xfer_set_rx_callback` /
  `sm8150_usb_xfer_tx_ecm`）；
- 该桥（`ue0` ifnet 模块、MTU/frame 边界、CRC/过滤、运行时 MAC 注入、
  TX 队列/busy 语义、RX mbuf 分配/失败计数）**不在 T-M2-02 的 payload
  构建范围**，需主控拆独立任务并在 T-M2-16 前完成；在此之前 SSH 不能
  在设备上工作，只有既有 UDP 5140 内核日志可用。

---

## 4. init 行为与网络/DNS 最小配置

### 4.1 网络常量（单一定义在 `raphael_recovery_payload.h`）

| 项 | 值 | 来源 |
| --- | --- | --- |
| 接口 | `ue0` | `docs/ARCHITECTURE.md:482`（USB CDC-ECM `ue0`） |
| 设备 IPv4 | `192.168.7.2` | `boards/raphael/board.toml:397-399`、`docs/ARCHITECTURE.md:482` |
| 前缀长度 | `/24`（`255.255.255.0`） | `docs/TASKS.md` T-M2-01/T-M1-15 要求 + 本契约 |
| 默认路由/网关 | `192.168.7.1` | `boards/raphael/board.toml:397`、`docs/ARCHITECTURE.md:482` |
| DNS | `192.168.7.1` | 项目最小配置：指向 USB 主机端点（与网关同址）；不硬编码公网 DNS，主机侧是否转发 DNS 由主机决定 |
| 内核日志 UDP | `5140`（手机→主机 `192.168.7.1:5140`） | `boards/raphael/board.toml:399`、`docs/ARCHITECTURE.md:482` |
| SSH 端口 | `22` | 本契约（Dropbear 默认端口，`manpages/dropbear.8` 默认 22） |

`image/recovery/` 的构建必须读取 `boards/raphael/board.toml [usb]` 并与
头文件/契约交叉校验，不一致则失败；禁止在实现中复制第二份常量。

### 4.2 init 启动流程（幂等、单一路径、无重试循环）

1. 读取 `sysctl kern.bootargs`；不含 `raphael_recovery=1` → 记录一次
   `recovery: not recovery profile`（可选轻量日志）并退出 0，不触碰网络。
2. 确认 `ue0` 存在；配置 `192.168.7.2/24`；添加默认路由 `192.168.7.1`
   （`net.route`/socket ioctl 语义由 T-M2-02 选取并经 host mock/单元测试）；
   确保 DNS 解析配置 `nameserver 192.168.7.1` 写入约定位置（rootfs 可写时
   为 `/etc/resolv.conf`；不可写则明确失败并记录，不静默跳过）。
3. 创建/校验运行时目录 `/private/var/tmp/raphael-recovery`（0700 root），
   运行时生成主机密钥（Dropbear `-R`，见第 6 节）；启动 Dropbear 绑定
   `192.168.7.2:22`；日志轻量输出到 `/private/var/log/raphael-recovery/`。
4. 任何一步失败：向 launchd stderr/日志写明确错误并以非零退出；不循环
   重试、不退回密码登录、不切换到 Wi-Fi/其他接口；`KeepAlive=false` 避免
   崩溃循环，内核日志 UDP 5140 仍是兜底观测通道。
5. 不写 `boot`/GPT/任意分区，不改 `userdata` 以外的存储，不持久化任何
   密钥；恢复诊断进程不常驻大内存任务。

`network.conf` 与 init 行为由 T-M2-02 以源码/配置实现，host tests 必须
校验配置文件字段、禁止字段、路径与 worker 的幂等性（mock syscall/配置层
即可，不依赖真机）。

---

## 5. 日志、SSH 通道与公钥/私钥约定

### 5.1 日志通道

- **内核日志（既有）**：USB CDC-ECM 原始帧上的 UDP
  `192.168.7.2 -> 192.168.7.1:5140`，由 T-M1-26 内核胶水发送；主机
  `tools/device logs` 监听 UDP 5140；本契约不改变其格式/端口。
- **用户态 recovery 日志**：`/private/var/log/raphael-recovery/` 下轻量
  日志（init/sshd stderr 捕获）；单文件有界并在启动时轮转/截断，日志不含
  密钥、口令、完整 bootargs 秘密、真实 MAC/序列号。禁止把 Dropbear
  日志发到公网/额外网络服务。

### 5.2 SSH 服务

- Dropbear 2024.86，`dropbear` server-only 构建（不构建 dbclient/scp/
  dropbearkey 客户端工具链，除非 init 运行期需要最小 keygen；`-R` 自动
  生成主机密钥由 Dropbear 自身完成）。
- 运行参数（T-M2-02 固定到 init 源码/配置并由测试断言）：
  - 仅公钥认证：禁用密码登录（`-s`；编译期 `DROPBEAR_SVR_PASSWORD_AUTH 0`，
    `DROPBEAR_SVR_PUBKEY_AUTH 1`）；
  - 仅监听 `192.168.7.2:22`（`-p 192.168.7.2:22`），不监听其他地址；
  - 禁用端口转发（`-j -k`），不启用 X11/agent 转发，不启用远程命令以外的
    额外服务；
  - 日志到 stderr（`-E`）由 init 捕获；不守护化/不由 initd 另行 fork 复杂
    管理器；主机密钥自动生成（`-R`），密钥文件位于
    `/private/var/tmp/raphael-recovery/`（运行时生成、禁止入库/打包），
    权限 0600；
  - root 仅允许公钥登录，授权公钥文件位于
    `/private/var/root/.ssh/authorized_keys`（0600 root:wheel，目录 0700；
    Dropbear 要求 `~/.ssh/authorized_keys` 仅 owner 可写，见 pin 源码
    `src/svr-authpubkey.c:463-472,528-564` 与 `manpages/dropbear.8:127,171`）；
    该 root 家目录路径需 T-M2-04/T-M2-16 用 rootfs `/etc/passwd` 复核。
- 不设默认口令/空口令；不支持密码认证；不提供匿名/无认证会话。

### 5.3 公钥/私钥输入约定（仅 gitignored 本机输入）

- 构建输入：`--authorized-keys <path>`；默认
  `inputs/recovery/authorized_keys`（`/inputs/*` 已由 `.gitignore`
  忽略，`tools/check` 拒绝其入库）。
- 公钥格式：每行标准 OpenSSH `authorized_keys` 行，类型仅允许
  `ssh-ed25519`（RFC 8709 / OpenSSH 格式；Dropbear 2024.86 支持）；
  允许空行与 `#` 注释，但至少 1 条有效公钥，拒绝无效 base64/类型/选项。
- 拒绝：文件缺失/为空、包含任何私钥标记（构建器以字符串检测而非打印内容）、
  路径位于 tracked 仓库内、路径穿越或符号链接逃逸。
- 构建器只把公钥写入 payload 的
  `private/var/root/.ssh/authorized_keys`（0600），manifest 只记录数量、
  类型与 SHA-256 摘要；stdout/stderr/日志不打印公钥内容。
- 主机私钥：永不进入构建输入；由用户保存在本机 SSH 配置中，`tools/device ssh`
  继续通过 CLI/环境 `RAPHAEL_DEVICE_SSH_IDENTITY` 或显式 config 使用；
  不硬编码家目录/私钥路径。主机 `known_hosts` 由用户按隐私策略处理
  （运行时主机密钥每次启动可变化，默认不写入仓库）。
- 测试只能用合成公钥 fixture；不得把真实用户公钥/私钥/设备 MAC/序列号
  写入仓库或证据。

---

## 6. sshd 上游来源、pin、许可与构建方式

- 上游：`https://github.com/mkj/dropbear`
- pin（已核验并写入 `pins/tooling.toml [dropbear]`，T-M2-01）：
  - version `2024.86`（`src/sysoptions.h:7` 定义 `DROPBEAR_VERSION "2024.86"`）；
  - tag `DROPBEAR_2024.86`（lightweight tag）→ commit
    `155639d40113a8ffc61aff3078e49f6e20090481`；
  - 归档 `https://codeload.github.com/mkj/dropbear/tar.gz/refs/tags/DROPBEAR_2024.86`
    SHA-256
    `d16285f0233a2400a84affa0235e34a71c660908079c639fdef889c2e90c9f5f`，
    2,838,980 B；
  - 许可：Dropbear 主体 MIT-style；LibTomCrypt/LibTomMath public domain；
    `sshpty.c` 来自 OpenSSH 3.5p1（BSD 风格），`atomicio`/`loginrec` 等
    来自 OpenSSH（BSD-2/3-Clause），`keyimport.c` 源自 PuTTY（MIT-style）；
    详见归档内 `LICENSE`（保留原许可与 `Origin` 记录）。
- 构建方式（T-M2-02 固定并记录 manifest）：
  - 只从.gitignored 缓存解包源码构建（源码不入库；`tools/fetch-inputs`
    扩展/读取 pin 由 T-M2-02 完成；缓存路径 `research/inputs/` 已忽略）；
  - 源码构建 server-only（`PROGRAMS="dropbear"`）；只启用公钥认证
    （密码认证关闭、PAM/utmp/wtmp/lastlog/syslog 关闭、X11/agent/端口转发
    关闭、zlib 可关闭）；使用归档自带 libtomcrypt/libtommath，无系统
    libcrypto 依赖；
  - 构建环境固定：`SOURCE_DATE_EPOCH` 固定、去除主机路径/用户名、确定性
    config.h/localoptions.h 与编译 flags 记录到 manifest；产物必须通过
    Mach-O/架构/哈希检查；
  - 如对 Dropbear 源码做本地补丁（例如路径/构建适配），补丁文件存入
    `image/recovery/patches/`，记录 `Origin:`、许可与补丁 SHA-256，并在
    构建清单中声明；无补丁则明确记录“unpatched”；
  - 由 T-M2-10 固定的 Darwin 工具链/签名链构建并 `ldid -Cadhoc` 签名，
    entitlements 最小化并记录哈希；不使用任何预编译二进制或不明来源产物。

---

## 7. 失败与回退语义

### 7.1 构建期（T-M2-02）

- 任一前置校验失败（缺/坏 Dropbear pin 或归档哈希、缺工具链、缺/空/
  非法授权公钥、私钥标记、路径落在 tracked 仓库、manifest 字段/哈希
  不一致、私有内容/真实 MAC/序列号）→ 非零退出、不写输出或不留半成品；
  已写临时输出清理或原子替换。
- 同一输入构建两次必须字节一致（tar/manifest/可执行文件在确定工具链下）；
  无墙钟、无随机、无主机路径。

### 7.2 运行期

- `init` 幂等：重复运行只重新校验并修复自身网络/进程状态，不重复添加
  路由（检测已存在则不重复）、不覆盖已有有效 authorized_keys（若文件
  缺失/权限错则按 payload 修复）。
- 无网络接口 `ue0`/地址配置/路由/DNS/sshd 启动任一失败：写出明确错误，
  非零退出，不无限重试、不静默忽略、不切换接口、不启用密码认证。
- Recovery 载荷失败不得阻止/破坏正常启动持久 `boot`；不写任何持久分区，
  不改 GPT/AVB/vbmeta；系统回退路径为正常启动持久 `boot` 镜像/重启或
  现有 `fastboot boot` RAM 启动回退流程；主机侧回退索引与证据规则不变
  （`docs/ARCHITECTURE.md` 7.3/9；`tools/device` 红线）。
- 安全失败：发现私钥/未授权公钥/非本机输入被尝试打包时构建失败；运行时
  不记录密钥，不开放密码/转发/额外网络。

---

## 8. 验证分层与测试矩阵

| 层级 | 内容 | 入口/证据 |
| --- | --- | --- |
| L0 | `./tools/check` 静态规则/敏感内容/pin/契约校验；ADR-0009 与契约字段/来源引用/头文件常量一致；无私有/旧仓内容 | `tests/test_recovery_contract.py`（T-M2-01） |
| L1 | 主机测试：头文件 freestanding 编译/静态断言；合成 fixture 载荷构建确定性/双次字节一致；缺/坏 pin、缺/坏授权公钥、私钥标记、路径穿越、tracked 路径、manifest 篡改/字段缺失均失败（mutation 必须失败） | `image/recovery/tests/`（T-M2-02） |
| L2 | 若后续涉 XNU 补丁（ifnet/启动集成）：`tools/xnu-tree verify` 可复现 + license/series | `tools/xnu-tree verify`（后续任务） |
| L3 | kernel CI（macOS）：ifnet 模块/patch 编译链接与 manifest marker | `.github/workflows/kernel.yml`（后续任务） |
| L4 | 载荷产物确定性：tar/manifest/二进制 SHA-256、签名 `ldid -Cadhoc` 标志、entitlements 哈希、无私有值；本机产物记哈希但只存 gitignored `artifacts/` | T-M2-02 报告/证据 |
| L5 | 真机 RAM 启动（不写闪存）：`fastboot boot` recovery 镜像；USB ECM `ue0`；UDP 5140 内核日志；`tools/device logs`；从主机用自己密钥 SSH 登录验证网络/路由/DNS/日志/无密码拒绝；归档到 `调试记录/<date>-m2-recovery/`（脱敏，仅本地） | T-M2-16（待设备恢复、T-M1-16 完成后） |
| L6 | 持久刷入/overlay 安装与复核/回退 | 必须用户明确确认、回退镜像/备份/发布 manifest 齐备（T-M2-16；本任务不做） |

本任务（T-M2-01）只做 L0 契约/文档测试；不声称 L1–L6 通过。

---

## 9. 已知阻塞项、所需决策与 T-M2-02 实施边界

### 9.1 阻塞项（必须有证据、不得臆造替代）

1. **Darwin 用户态工具链缺失（T-M2-10）**：`pins/tooling.toml` 当前只有
   `ldid`/Python 依赖/主机基线，`pins/xnu.toml [runner]` 是 macOS kernel
   CI 的 Xcode 16.2；仓库无 iOS SDK/头文件/libSystem/dyld/ld64/lld 构建链
   与 entitlements 流程。**所需决策/后续**：T-M2-10 固定开源可复现工具链
   或声明私有 SDK 本机输入边界；在此之前 T-M2-02 只能构建配置/脚本/
   bundle 契约与确定性 tar/manifest，涉及 Mach-O 可执行文件的构建必须
   明确失败（不生成假二进制），不得伪造真机可运行产物。
2. **USB ECM BSD `ifnet` 桥缺失**：T-M1-26 无 `ue0` 接口（见 3.3 与
   `kernel/subsystems/usb/manifest.toml:19-25`）。**所需决策/后续**：主控
   必须拆出 `usb` ifnet 桥任务（或明确并入后续内核任务）；T-M2-02 不实现
   内核驱动。无此桥时 payload 即使构建成功也不能提供 SSH。
3. **载荷注入/启动前置未落地**：
   - T-M2-05 根卷读写挂载未实现（当前只读 HFS+，storage manifest limits）；
   - T-M2-03/T-M2-13 runtime overlay 最小真实覆盖集未落地；
   - T-M2-14 XNU 用户态启动 `/sbin/launchd` 最小路径未实现；
   - recovery profile 门控 boot-arg `raphael_recovery=1` 尚未登记
     （`boards/profiles/recovery.toml` 当前 `bootargs = []`）。
   **所需决策/后续**：确认采用“overlay + launchd job + 已登记 profile
   marker”路线（ADR-0009 推荐），由后续任务注册 boot-arg 并落实 overlay/
   launchd；若不采用该路线，需另立 ADR（例如直接替换 init hook 需新内核
   补丁与证据）。T-M2-01 不修改 profile/manifest/boot/。
4. **签名/AMFI/entitlements 与 Dropbear Darwin 构建未真机验证**：研究根
   卷跳过 `IOSecureBSDRoot`（T-M1-25 patch 0003）但 `ldid -Cadhoc` 标志、
   entitlements、arm64 二进制在 arm64e 内核的 exec/AMFI 行为未在设备验证；
   Dropbear 2024.86 对 iOS/Darwin 的编译适配尚未实测。**所需决策/后续**：
   T-M2-10/T-M2-16 验证并记录；不宣称已可用。
5. **可选后续路线（需用户决策才启动）**：若用户要求完全独立于 XNU/
   用户态 rootfs 的 recovery OS（独立 Linux initramfs），必须新立 ADR、
   锁定 Linux 内核/构建链/DTB 与 boot 路径并单独立项；本 ADR-0009 不采用
   （见第 2 节比较）。T-M2-01 不预置该路线代码/开关。

### 9.2 T-M2-02 实施边界（据此可直接开工）

**必须做（in scope）**：

- 在 `image/recovery/` 实现最小 recovery 载荷构建（Python/脚本 + 源码/配置）：
  读取 `boards/raphael/board.toml [usb]`/本契约/`pins/tooling.toml`
  （`[ldid]`、`[dropbear]`），校验并生成第 2 节的 payload 树、确定性 USTAR
  tar 与 manifest；输出仅写 gitignored `artifacts/recovery/<version>/`。
- 实现/固定 `raphael-recovery-init` 源码（按第 4/5/7 节，含 profile marker
  检查、网络/DNS 配置、Dropbear 进程启动/日志/失败语义）；配置
  `network.conf`、LaunchDaemon plist、授权公钥处理；Dropbear 源码从 pin
  构建（工具链可用时），缺工具链明确失败；`tools/fetch-inputs` 纳入
  Dropbear pin 校验（如需要更新工具/测试并在报告说明）。
- host tests（不依赖网络/私有输入/真机）：确定性双构建、tar/manifest
  交叉校验、缺/坏 pin、缺/坏授权公钥、私钥标记、路径穿越/tracked 内容、
  敏感内容扫描、配置/plist 一致性、mutation 必须失败；记录产物 SHA-256
  （有工具链时）但不入库。
- 更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`（如需）；不改 `docs/TASKS.md`。

**明确不做（out of scope）**：

- 不改 `boot/`、`boot/device/`、`boot/common/include/raphael_boot_contract.h`
  或已验收 boot 行为；不改 `docs/TASKS.md`；不改 `boards/raphael/board.toml`
  真机事实（除非发现校验缺口需主控另行决策）。
- 不实现 kernel ifnet `ue0` 桥/XNU 补丁（单独任务）；不实现 T-M2-10 工具链
  pin（但消费其产物）；不实现 runtime overlay 安装事务（T-M2-03/13）、
  rootfs 构建（T-M2-04）、launchd 启动（T-M2-14）。
- 不接触真机/不写闪存/不做持久安装；不复制/引用旧仓代码/脚本/镜像；
  不提交私有输入/密钥/真实设备标识/第三方源码。
- 若发现单任务范围过大（例如必须同时做工具链/kernel ifnet 才能验收），
  立即停下报告主控拆卡，不硬塞、不伪造通过。

---

## 10. 来源与交叉引用

- ADR：[`docs/adr/0009-recovery-payload-abi.md`](../../docs/adr/0009-recovery-payload-abi.md)
- 契约头：[`boot/common/include/raphael_recovery_payload.h`](../common/include/raphael_recovery_payload.h)
- 网络/板级事实：`boards/raphael/board.toml:359-399`（`[usb]` 与
  host/device 地址、UDP 5140）、`docs/ARCHITECTURE.md:479-484`（8.2 传输与
  观测通道）、`docs/ARCHITECTURE.md:524-525`（M1/M2 里程碑）
- 引导/内核现状：`boot/device/README.md:83-136,227-243`、
  `boot/README.md`、`boot/common/include/raphael_boot_contract.h`、
  `docs/TASKS.md` T-M1-15/T-M2-01/T-M2-02
- XNU pinned `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`（`pins/xnu.toml
  [xnu].commit`）：
  - `bsd/kern/bsd_init.c:446-464`（`rd=md0` 判定）、`:884-940`（根挂载/
    rootauth）、`:1049-1105`（`mountroot_post_hook` → `bsdinit_task` →
    `load_init_program`）；
  - `bsd/kern/kern_exec.c:7170-7177,7210-7266`（init 搜索 `/sbin/launchd`）；
  - `bsd/kern/kern_sysctl.c:2206-2220`（`kern.bootargs` sysctl）；
  - `bsd/dev/memdev.c:112,483-543`（`CONFIG_MEMDEV_INSECURE` 限制）；
  - `config/MASTER.arm64:36-38`、`config/MASTER.arm64.iPhoneOS:39-41`
    （`inet`/网络模块）；
  - `bsd/net/kpi_interface.c:181,1342-1356`（`ifnet_allocate`/
    `ifnet_output`）、`bsd/net/dlil.c:3543-3560,6551`
    （`ifnet_input`/`dlil_output`）、`bsd/net/ether_inet_pr_module.c:560-583`
    （INET attach）、`bsd/net/if_fake.c:3610-3725`（ifnet 使用示例）
- 仓库内已验收模块/补丁：
  - `drivers/soc/sm8150/usb/include/sm8150_usb_glue.h:28-29,129`、
    `drivers/soc/sm8150/usb/include/sm8150_usb_xfer.h:238-239,267-269,298-314`、
    `drivers/soc/sm8150/usb/src/sm8150_usb_xnu_glue.c:258-297`；
  - `kernel/subsystems/usb/manifest.toml:19-25`；
  - `kernel/subsystems/storage/manifest.toml:19-23`；
  - `kernel/patches/xnu-11215.81.4/core/0003-bind-read-only-ufs-root-to-hfs-mount.patch`、
    `0004-start-usb-glue-before-root-mount.patch`；
  - `pins/tooling.toml [ldid]`（第 10-22 行）与 `[dropbear]`（第 24-40 行）；
  - `pins/xnu.toml [xnu]`/`[runner]`（第 12-21、54-66 行）；
  - `tools/device` 配置约定与 `docs/HOST-SETUP.md` 第 6 节。
- Dropbear pin 归档内引用（`DROPBEAR_2024.86`）：`LICENSE`（许可汇总）、
  `src/sysoptions.h:7`（版本）、`src/svr-authpubkey.c:463-472,528-564`
  （`~/.ssh/authorized_keys` 与权限检查）、`manpages/dropbear.8:29-58,127,171-186`
  （`-R/-F/-E/-s/-j/-k/-p` 与 host key/authorized_keys 说明）。


---

## 11. T-M2-02 实现落地记录（契约实现；真机验证仍归 T-M2-16）

- **实现目录**：`image/recovery/`（`README.md`、`build.py`、`src/{init_core.c,init_darwin.c}`、`include/raphael_recovery_init.h`、`tests/test_init_core.c`、`entitlements/{init,dropbear}.plist`、`patches/`）；`tools/build recovery` 统一入口；macOS CI `.github/workflows/recovery.yml`；主机测试 `tests/test_recovery_payload.py`、`tests/test_recovery_ci.py`。
- **门控 boot-arg 已登记**：`kernel/subsystems/core-kernel/manifest.toml` 新增 `[[boot_args]] name="raphael_recovery" kind="debug-only" default="1" owner="core-kernel" source=...`，`boards/profiles/recovery.toml` 引用 `bootargs = ["raphael_recovery"]` 生成 token `raphael_recovery=1`；`daily`/`debug` 不引用；前文第 3/9 节的“尚未登记”为 T-M2-01 状态记录，T-M2-02 已完成登记并以 `tests/test_recovery_payload.py`/config-truth 测试锁定。
- **构建事实**：`board.toml [usb]` 与契约头交叉校验后生成 `network.conf`/manifest `network`/`channels`；authorized_keys 仅来自 gitignored 默认 `inputs/recovery/authorized_keys` 或 `--authorized-keys`（存在/非空/仅 `ssh-ed25519`/拒绝私钥标记/选项前缀/错误 blob/tracked 路径/符号链接/路径穿越；原文不进 manifest/log）；Dropbear 2024.86 从 pin 源归档解包 + 本地补丁 `patches/0001-accept-noop-recovery-flags.patch`（Origin/license/hash 记录于 `patches/ORIGIN.toml` 与 payload/manifest）；`ldid -Cadhoc` 签名 + 最小 entitlements；确定性 USTAR tar + `manifest.json` 原子输出；所有失败无半成品、不打印密钥。
- **init 实现**：`init_core.c` 可移植（marker 精确 token 门控/network.conf 严格 7 键校验/固定 dropbear argv 无 shell/有界日志预算/幂等与失败不重试，C host tests + mutation）；`init_darwin.c` 使用公共 BSD/POSIX API（`sysctlbyname("kern.bootargs")`、`ue0` socket ioctl、PF_ROUTE `RTM_ADD` EEXIST 幂等、`/etc/resolv.conf` 写入+fsync、runtime/.ssh/authorized_keys 权限检查/修复、fork/exec Dropbear + pipe stderr 捕获截断 64 KiB、信号转发）。未确认的私有 API/真机行为未臆造；AMFI/entitlements、实际网络/SSH 登录/root 家目录核对待 T-M2-16。
- **构建命令/验证**：`./tools/fetch-inputs --fetch` → `python3 image/recovery/build.py build --root . --authorized-keys <gitignored> --output artifacts/recovery/<ver>` 或 macOS `./tools/build recovery --xcode-sdk --ldid inputs/userland/toolchain/ldid_macosx_x86_64 --authorized-keys inputs/recovery/authorized_keys --output artifacts/recovery-ci/run1` + `--verify` + `diff -r run1 run2`；`./tools/check` 覆盖 host tests。
- **未测/遗留**：运行时 overlay 条目注入、rootfs/launchd 实际启动、ue0 IPv4/路由/DNS/Dropbear SSH 登录/AMFI/PAC/arm64e 真机行为归 T-M2-16（及后续 overlay 条目）；本亦不声称设备可用。本记录不修改 `docs/TASKS.md`、`boot/` 已验收实现或 ADR-0009 已冻结语义。
