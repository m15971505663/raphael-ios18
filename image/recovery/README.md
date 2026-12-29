<!-- SPDX-License-Identifier: BSD-2-Clause-Patent -->
# image/recovery — 最小 recovery 诊断载荷构建（T-M2-02）

实现 [`docs/adr/0009-recovery-payload-abi.md`](../../docs/adr/0009-recovery-payload-abi.md)
与 [`boot/recovery/README.md`](../../boot/recovery/README.md) 契约：确定性构建
recovery 诊断载荷 USTAR tar + manifest，供后续 `runtime/overlay.toml` 安装到
rootfs，由 `System/Library/LaunchDaemons/org.raphael.recovery.plist` 启动
`/usr/local/libexec/raphael-recovery/init`。产物只写入 gitignored
`artifacts/recovery/<version>/`，不入库；真实设备安装/运行验证归 T-M2-16。

## 输入（单一事实来源，禁止复制常量）

- `boards/raphael/board.toml [usb]`：`host_address`（192.168.7.1）、
  `device_address`（192.168.7.2）、`log_udp_port`（5140），构建时与契约头
  交叉校验，不一致即失败。
- `boot/common/include/raphael_recovery_payload.h`：contract version、
  format/target ABI、`ue0`、`/24`、默认路由/DNS、UDP 5140、SSH 22、路径与
  `raphael_recovery=1` marker；头部 schema 与固定值由 `build.py` 解析校验。
- `pins/tooling.toml [dropbear]`（Dropbear 2024.86）、`[ldid]` 与
  `[userland_toolchain]`；Dropbear 源码只从 gitignored 缓存
  `research/inputs/releases/DROPBEAR_2024.86`（`tools/fetch-inputs` 已纳入该
  archive pin，校验 size/sha256）解包，不入库。
- `image/recovery/patches/`：本地 Dropbear 补丁（`ORIGIN.toml` 记录
  Origin/license/sha256；当前 1 个补丁，见 `patches/README.md`）。补丁哈希
  或 `patch -p1 --fuzz=0` 应用失败即中止构建；无补丁时明确记录
  `patch_state = "unpatched"`。
- 本机授权公钥：默认 gitignored `inputs/recovery/authorized_keys` 或显式
  `--authorized-keys <path>`。必须存在、非空、仅 `ssh-ed25519` 标准行
  （校验 OpenSSH blob：内层 type 长度 11 + key 长度 32 共 51 字节、canonical
  base64）、拒绝私钥标记/选项前缀/非 ed25519/tracked 仓库路径/符号链接/
  路径穿越。公钥原文只在 payload 文件中出现；manifest 仅记录数量/类型/
  SHA-256，stdout/stderr/日志不打印公钥内容。
- 工具链：复用 `userland/build_framework.py`（T-M2-10/T-M2-19 方案 B）。
  Linux 本机可用显式模式（fake/本机工具链测试）；真实 arm64e/iOS Mach-O
  在 macOS CI runner (`macos-15-intel`) 通过 `--xcode-sdk`（Xcode iPhoneOS
  SDK 的 `clang`/`ld` + 按 pin 校验的 `ldid -Cadhoc`）构建。无工具链/SDK/
  ldid 或版本不符即失败，不伪造二进制、不搜索 PATH、不引入预编译产物。
- 最小 entitlements：`entitlements/{init,dropbear}.plist` 仅
  `com.apple.private.security.no-sandbox` + `platform-application`；真机
  AMFI/实际权限待 T-M2-16 验证。

## 输出（原子发布，失败不留半成品）

```text
artifacts/recovery/<version>/
├── payload/
│   ├── usr/local/libexec/raphael-recovery/init               0755
│   ├── usr/local/libexec/raphael-recovery/dropbear           0755
│   ├── usr/local/libexec/raphael-recovery/ORIGIN.toml        0644
│   ├── etc/raphael/recovery/network.conf                     0644
│   ├── private/var/root/.ssh/authorized_keys                 0600
│   └── System/Library/LaunchDaemons/org.raphael.recovery.plist 0644
├── raphael-recovery-<version>.tar   确定性 USTAR（路径排序、mtime=0、
│                                    uid=gid=0、uname/gname 空、固定 mode）
└── manifest.json                    schema_version=1 / contract_version=1
```

`manifest.json` 按契约包含 `format="ustar"`、`target_abi="darwin-macho-arm64"`、
`target_platform="ios-18.7.8"`、`version`、`board{path,sha256}`、`network`、
`channels`、按 path 排序的 `files{path,size,sha256,mode,owner}`、
`authorized_keys{present,count,sha256,key_types}`（无原文）、`sshd`
（pin 字段 + `build{source_patched,patch_state,patches,config_sha256,
localoptions_sha256,default_options_guard_sha256,compile_flags,options,
object_count}` 记录编译期禁用密码/PAM/转发/X11/agent/syslog/utmp/sftp 与
Dropbear 编译 flags）、`signing{init,dropbear}`（ldid 版本、`-Cadhoc`、
entitlements 路径/SHA-256、CodeDirectory flags/adhoc/嵌入 entitlements
摘要）、`toolchain`（mode/triple/arch/min_os、工具与 SDK 标识/哈希、pin
哈希；不含主机绝对路径）与 `blockers`（剩余运行时/真机未验证项）。

## init / Dropbear 行为（契约第 4/5/7 节）

- `src/init_core.c`（可移植核心，``tests/test_init_core.c`` 主机编译运行）：
  仅当 `kern.bootargs` 含独立 token `raphael_recovery=1` 才继续；否则记录
  `recovery: not recovery profile` 并以 0 退出且不触碰网络/文件。严格解析
  `network.conf` 7 个键并与契约常量逐项比对（缺/多/重复/值不一致/CRLF 均
  拒绝）。固定 `dropbear` argv：`[sshd_path, -F, -E, -R, -s, -j, -k, -p,
  <ipv4>:<22>, -P, <runtime>/dropbear.pid]`（无 shell 拼接）。有界日志预算
  64 KiB（`RAPHAEL_RECOVERY_LOG_BYTES_LIMIT`，契约 5.1/7.2 轻量有界）。
  任一网络/DNS/运行时目录/authorized_keys/sshd 步骤失败：记录固定错误信息
  并返回非零，不重试、不切换接口/密码、不写持久分区；重复运行幂等。
- `src/init_darwin.c`（Darwin/iOS 胶水，仅公共 BSD/POSIX API）：读
  `sysctlbyname("kern.bootargs")`（pinned XNU `bsd/kern/kern_sysctl.c`)；
  socket ioctl 配置 `ue0` IPv4 `/24` 与 IFF_UP；PF_ROUTE `RTM_ADD` 默认路由
  （`EEXIST` 视为幂等成功）；写 `/etc/resolv.conf` `nameserver 192.168.7.1`
  （fsync，失败明确报错）；创建/收紧 runtime/log 目录 0700、`.ssh` 0700、
  `authorized_keys` 0600（不覆盖已有有效文件，缺失则失败）；打开有界
  `init.log`；fork/exec Dropbear 并以 pipe 捕获 stderr，超过 64 KiB 截断并
  记录一行 marker；`SIGTERM/INT/HUP` 转发子进程；`KeepAlive=false`。
- Dropbear：pinned 2024.86 仅服务端构建（`PROGRAMS="dropbear"` 源清单由
  `Makefile.in` 解析），使用归档自带 libtomcrypt/libtommath；`config.h`/
  `localoptions.h` 确定性生成（Darwin/iOS 特性宏、无 PAM/zlib/syslog/utmp/
  wtmp/lastlog、仅公钥认证、无密码/端口转发/X11/agent/sftp；运行时主机密钥
  路径指向 `/private/var/tmp/raphael-recovery/`，`-R` 运行时生成、不入库）。
  本地补丁 `patches/0001-accept-noop-recovery-flags.patch`（Origin/license/
  sha256 记录于 `ORIGIN.toml` 与 manifest）让 `-E/-s/-j/-k` 在对应功能
  编译期关闭时仍作为无操作参数被接受，使契约固定 argv 与最小攻击面统一。
  产物经 `ldid -Cadhoc -S<entitlements>` 签名并校验 arm64e Mach-O、
  LC_CODE_SIGNATURE、CS_ADHOC flags=0x2 与嵌入 entitlements。

## 入口

```sh
./tools/fetch-inputs --fetch        # 拉取 pinned Dropbear archive 到 research/inputs/
python3 image/recovery/build.py build --root . \
  --authorized-keys inputs/recovery/authorized_keys \
  --output artifacts/recovery/0.1.0
# macOS CI 方案 B（真实 arm64e Mach-O 载荷；工作流同款）：
./tools/build recovery --xcode-sdk \
  --ldid inputs/userland/toolchain/ldid_macosx_x86_64 \
  --authorized-keys inputs/recovery/authorized_keys \
  --output artifacts/recovery-ci/run1
./tools/build recovery --verify artifacts/recovery-ci/run1
./tools/check                       # 包含 tests/test_recovery_payload.py 与 CI 静态测试
```

无 `--xcode-sdk` 时显式模式配置见 `userland/README.md`（工具/SDK 必须在
gitignored `inputs/` 下或仓库外）。`--check` 只校验契约/board/pin/patch/
公钥定位；`--verify` 独立重算 manifest/tar/payload/签名并校验。

## 测试与未测项

- `tests/test_recovery_payload.py`：契约/board/header/network.conf 同步、
  boot-arg 注册与 recovery profile token、fetch-inputs Dropbear pin、
  authorised_keys 正负例与不泄漏、Dropbear pin/archive/补丁/toolchain 失败、
  双构建字节一致、tar/manifest/plist/ORIGIN 校验、输出篡改、manifest
  mutation（必须失败）、xcode/xcrun 模式、C init core 主机测试与源码
  mutation（必须失败）。
- `tests/test_recovery_ci.py`：`.github/workflows/recovery.yml` 静态策略与
  mutation；macOS CI run `52627729806` 成功（Xcode 16.4/16F6、SDK
  `iphoneos18.5`、ldid `v2.1.5-procursus8 -Cadhoc`，run1/run2 字节一致、
  `--verify` OK，artifact `recovery-payload`：init 53,168 B sha256
  `9817616e8357ca91be5da1ed3f50abb20916254add5838a252f54bb59ccd6385`、
  dropbear 293,024 B sha256
  `6d125cf9cc70dc79769f9474101e32f3b828c3302b1d7e7bedb6ee8b868b8e5b`
  均 Mach-O 64-bit arm64e (caps: PAC00) executable，tar 358,400 B
  `e731bef7…`、manifest `75d20bd4…`）；记录在 `docs/STATUS.md` 与工作区证据
  `调试记录/2026-12-30-tm2-02-recovery/`。
- 未测/遗留：真机安装/AMFI/entitlements/arm64e 执行、实际 `ue0` 路由/DNS/
  sshd 登录、rootfs `/etc/passwd` root 家目录确认与 overlay 条目归
  T-M2-16/T-M2-13 后续；本任务不接触设备、不写闪存、不提交产物/密钥。
