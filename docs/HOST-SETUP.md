# 主机与 CI 环境准备

> 更新时间：2026-12-30
> 主机：Ubuntu 24.04，x86_64，24 核 / 15 GiB RAM / 可用磁盘约 349 GiB
> 检查入口：`./tools/preflight`

## 1. 本机工具状态

| 工具/能力 | 状态 | 说明 |
| --- | --- | --- |
| Python 3.12 | ✅ | 系统 `/usr/bin/python3`；`tomllib`、`lzfse` 模块可用 |
| clang/gcc/ld.lld | ✅ | 主机 C/C++ 测试与辅助构建 |
| git / gh | ✅ | `gh` 已登录 `m15971505663`，token 已含 `workflow` scope |
| fastboot / adb | ✅ | platform-tools 37.0.3；设备已连接（2026-12-28 只读基线见 `调试记录/2026-12-28-device-baseline/`） |
| mtools（mcopy 等） | ✅ | 操作 FAT 镜像/提取本机 `bluetooth.img` 内固件 |
| lzfse / zstd / unzip / 7z | ✅ | Apple 固件解压、镜像/压缩处理 |
| hfsprogs（`mkfs.hfsplus` / `fsck.hfsplus`） | ✅ | 已安装（`/usr/sbin/`）；`hfsplus` 用户态工具实测 `hpmount` 对普通镜像文件挂起，**不依赖**，rootfs 组装走 VM 路线 |
| ldid | ✅ | 上游 ProcursusTeam/ldid `v2.1.5-procursus8` Linux x86_64，安装到 `~/.local/bin/ldid`；SHA256 `d7d8c8b0…` |
| Docker | ✅ | daemon 29.1.3 可用（用户 zengfan 在 docker 组），`ubuntu:24.04` 容器已测试 |
| KVM | ✅ | `/dev/kvm` 当前用户可读写（ACL）；`qemu-system-x86_64 -accel kvm` 实测可启动 |
| QEMU | ✅ | 8.2.2（`qemu-system-x86_64`、`qemu-img`、`qemu-nbd`） |
| GitHub 代理 | ✅ | 直连 GitHub 超时；使用本地 clash `http://127.0.0.1:7897`（push/fetch 可加 `https_proxy`） |

## 2. 本机工具安装记录（无 sudo）

```sh
# ldid (upstream release)
curl -fsSL -x http://127.0.0.1:7897 \
  -o /tmp/ldid_linux_x86_64 \
  https://github.com/ProcursusTeam/ldid/releases/download/v2.1.5-procursus8/ldid_linux_x86_64
install -m 0755 /tmp/ldid_linux_x86_64 ~/.local/bin/ldid

# hfsprogs 已由系统提供；如需用户态 hfsplus 工具，可 apt-get download hfsplus libhfsp0t64 解包到 ~/.local（本机不作为依赖）
```

> `ldid` 版本/pin 应写入 `pins/tooling.toml`（M0 待办），发布记录记录 SHA256。

## 3. Rootfs 构建环境策略（T-M2-04 + T-M2-18）

- **不在宿主直接 loop mount/写 HFS+，不要求 sudo**；正式组装在**一次性 QEMU/KVM
  Linux VM**（`image/vm/`，initramfs 工具链）内完成（ADR-0006）。
- 已验证：宿主 QEMU 8.2.2 + `/dev/kvm` 可由 `tools/build rootfs` 调用；宿主
  `fsck.hfsplus -n`（`540.1.linux3`）用于输出校验；Docker 29.1.3 仅用于**一次**
  构建/导出 pinned 工具链镜像（后以文件方式使用 vmlinuz/initramfs，rootfs 构建本身
  不访问网络）。
- pinned VM 工具链（`pins/tooling.toml [rootfs_toolchain]`，来源/许可见
  `image/README.md`）：Ubuntu 24.04 base digest + 精确 apt 包版本、`unzip`、
  `hfsprogs`、`e2fsprogs`、`python3-cryptography`、`lzfse`、`ldid v2.1.5-procursus8`、
  `apfs-fuse`（source commit + lzfse submodule 校验构建）与 Ubuntu
  `6.8.0-155-generic` 内核/模块。准备/校验：
  ```sh
  python3 image/vm/build_toolchain.py build --output artifacts/toolchain/rootfs-vm
  python3 image/vm/build_toolchain.py validate --toolchain artifacts/toolchain/rootfs-vm
  # 或 ./tools/build rootfs --prepare-toolchain
  ```
  产物在 gitignored `artifacts/toolchain/rootfs-vm/{vmlinuz,initramfs.cpio.zst,toolchain.json}`；
  镜像构建需网络一次（GitHub 下载可用 `https_proxy` 环境变量，脚本仅通过 curl 使用，
  apt 直连），rootfs 构建阶段 QEMU `-nic none` 无网络。
- 命令（详见 `image/README.md`）：
  - `./tools/build rootfs --check-layout`：纯布局校验（无私有输入/VM，CI `host.yml` 运行）；
  - `./tools/build rootfs --dry-run --ipsw <private.ipsw> [--expected-sha256 ... --expected-size ...]`：
    校验布局、IPSW 指纹/AEA 头、工具链哈希、QEMU 版本与宿主 `fsck.hfsplus`，输出
    计划（不写文件、不联网、不取 key）；
  - `./tools/build rootfs --ipsw <private.ipsw> --output artifacts/rootfs/<ver> [--aea-key-pem ...]`：
    宿主创建临时工作区→QEMU/KVM VM 内 AEA 解密、APFS 提取、PAC 重写+ldid 重签、
    HFS+ 载荷注入/firstboot→宿主校验 guest 结果/镜像大小/sha256/`fsck.hfsplus -n`→原子
    发布仅 `rootfs-base-<ver>.img` + `manifest.json`（schema v2）；失败清理临时
    key/scratch/脚本，不发布半成品；
  - `./tools/build rootfs --validate-manifest <manifest> --image <img>` 校验 manifest v2。
- 主机测试依赖：`.github/workflows/host.yml` 先运行
  `python3 -m pip install --require-hashes --no-deps -r image/requirements-host-tests.txt`
  （cryptography/cffi/pycparser/lzfse pinned wheel/sdist hashes），再运行 `./tools/check`。
- 真实本机 smoke（私有 IPSW）脱敏记录见 `调试记录/2026-12-29-tm2-18-rootfs/`；
  未接入 `rootfs.yml` 私有 CI（T-M2-18 只做本地受控 VM 流程）。

## 4. CI（GitHub Actions）

- 仓库：`m15971505663/raphael-ios18`（私有）。
- Actions：已启用；默认 `GITHUB_TOKEN` 权限 `read`。
- Workflows：
  - `host.yml`：Ubuntu 24.04，push/PR 安装 pinned host test Python 依赖后运行 `./tools/check`（静态检查 + 主机测试）、`./tools/build drivers`、`./tools/build runtime` 骨架构建与 `rootfs --check-layout`。
  - macOS 工具链探测（临时 `macos-probe`，run 52214468734；已记录后移除 workflow）：`macos-15-intel` 可用，runner image `macos-15` 20261215.0925.1 → **macOS 15.8.3 (24H241)**、**Xcode 16.4 (16F6)**、Apple clang 17.0.0、Python 3.14.7、15 GiB RAM / 4 vCPU、根卷可用约 104 GiB。`kernel.yml` 固定使用 `macos-15-intel`；xnu-11215.81.4 构建按 pins/xnu.toml 选用 runner 上的 **Xcode 16.2 (16C5032a)** 作为 era-matched 工具链（RELEASE VMAPPLE，run 52243104410 成功；DEVELOPMENT 的 UBSan verifier 需后续单独处理）。
  - `kernel.yml`（T-M0-08 / T-M1-02）：push 修改 pins/xnu、kernel/patches、kernel/module_contract.py、kernel/ci_modules.py、kernel/manifest.py、kernel/subsystems/**、drivers/**、boards/raphael/modules.toml、boards/profiles/**、tools/build 或 workflow 时触发，也可手动 `workflow_dispatch`；运行 driver 主机测试、按 `modules.toml` + `module.json` 通用编译/链接启用模块，产出 `kernel-macho` artifact（`kernel.macho` + `kernel-manifest.json`）。
  - `rootfs.yml` / `release.yml`：待 `image/`、`release` 工具落地后接入；Apple 文件/私有固件只放本地或私有 runner 缓存/secret，不入 artifact 公开分发。
- 推送注意：当前环境直连 GitHub 超时，`git push` 需要 `https_proxy=http://127.0.0.1:7897`；`gh`/Actions 调用正常。

## 5. 设备侧（延后）

- 已完成（2026-12-28，T-M1-PRE-01，验收 commit `bf254e9`）：设备经 USB CDC-ECM SSH + fastboot 只读采集；`tools/device state`（`usb-ssh`/`fastboot`）、`ssh`、`preflight --json` 真机通过（`ok=true`：unlocked yes、battery-voltage=4413、rollback 3 条、backup 引用存在，原始 getvar 重定向到 gitignored 0600 `inputs/device/getvar-all-20261228-194850.txt`）；`boards/raphael/device.lock.toml` 补齐 `wifi_mac` 与 `[baseline]`（chmod 600）、`artifacts/boots/index.json` 记录当前 boot `boot-opt4-0314-wifi18rates-release.img`（sha256 `25b785d2…`）与 3 个回退镜像；rootfs 来源镜像 `root-flash.simg` sha256 `48aab2f9…`；备份 `MANIFEST.sha256` 52/52；现场摘要写 `inputs/device/baseline-2026-12-28.json`，脱敏证据 `调试记录/2026-12-28-device-baseline/`。未写闪存。
- 该步骤不阻塞 M0 主机/CI 开发，进入 M1 真机验证前完成。

## 6. 设备观测、RAM 启动与受控主机侧扩展（`tools/device`，T-M1-04 / T-M1-21 / T-M2-15）

- 入口：`tools/device`（Python，SPDX BSD-2-Clause-Patent）。已实现 `state`/`preflight`/`logs`/`ssh`（只读）、受控 RAM-only `ram-boot --image <img>`，以及 T-M2-15 主机侧扩展 `overlay`/`shot`/`reboot`/`smoke`；`flash-boot`/`erase` 仍未实现，调用会明确非零报错，不伪装成功。
- 配置优先级：CLI > `RAPHAEL_DEVICE_*` 环境变量 > `--config` 指定的显式 TOML 文件；SSH 目标/身份无内置默认值。
  - 环境变量：`RAPHAEL_DEVICE_CONFIG`、`RAPHAEL_DEVICE_USB_TARGET`、`RAPHAEL_DEVICE_WIFI_TARGET`、`RAPHAEL_DEVICE_SSH_IDENTITY`、`RAPHAEL_DEVICE_BACKUP_REFERENCE`、`RAPHAEL_DEVICE_ROLLBACK_INDEX`。
  - 配置键：`usb_ssh_target`、`wifi_ssh_target`、`ssh_identity`、`backup_reference`、`rollback_index`（其它键忽略，不打印配置内容）。
- 常用命令：
  ```sh
  tools/device state [--json]
  tools/device preflight --rollback-index <index.json> --backup-reference <backup-ref>
  tools/device ram-boot --image <boot.img> [--board boards/raphael/board.toml] \
    [--rollback-index artifacts/boots/index.json] [--log-out logs/ram-boot.log] [--json]
  tools/device logs --out logs/kernel.log --duration 10
  tools/device ssh -- <remote-command>
  tools/device overlay install|verify|rollback --via local --local-root <dir> \
    [--package <runtime-output-or-tar>] [--version <ver>] [--confirm] [--dry-run] [--json]
  tools/device overlay install|verify|rollback --via ssh --usb-target <u@h> \
    [--package <runtime-output-or-tar>] [--version <ver>] [--confirm] [--dry-run] [--json]
  tools/device shot --out <file> --usb-target <u@h> [--dry-run] [--json]
  tools/device reboot normal|poweroff --confirm --usb-target <u@h> [--dry-run] [--json]
  tools/device smoke --profile daily [--via-ssh --usb-target <u@h>] [--out <dir>] [--dry-run] [--json]
  ```
- 行为约定：
  - `state`：无设备/未配置 SSH 目标时输出 `state: offline` 返回 0；fastboot 探测超时返回非零并提示杀挂起 fastboot 进程、长按电源+音量下 10–15 s 重进。
  - `preflight`：先探测 `fastboot devices`（无设备时快速失败、不等待 `getvar`），再把 `fastboot getvar all` 重定向到绝对 0600 常规文件（不接管道、不打印 serialno 等字段），解析 `unlocked` 与电量（`battery-voltage`/`battery-soc`）；检查回退索引（默认 `artifacts/boots/index.json`，schema `{"current":{"image","sha256"},"rollback":[{"image","sha256"}]}`）与已存在的备份引用文件；独立失败一次列全并返回非零。
  - `ram-boot`（T-M1-21，**RAM-only，不写闪存**）：前置校验镜像存在/可读、经 `boot/pack` 自动识别 Android boot v0/v2 并校验结构/大小 ≤ `boards/raphael/board.toml [storage].boot_size_bytes`（`--board` 可覆盖）、设备处于 fastboot 模式、只读记录当前 boot/回退索引（current sha256/rollback 数量/索引 sha256，默认 `artifacts/boots/index.json` 或 `--rollback-index`，**绝不修改/覆盖索引**）；随后仅执行 `fastboot boot <绝对镜像路径>`，拒绝任何 `flash`/`erase`/`format`/`oem`/`fetch`/`reboot` 参数或命令。合并 stdout/stderr 捕获以识别可能出现在 stderr 的 `OKAY`（拒绝 `FAILED`、非零 rc、rc=0 无 `OKAY`）；默认命令超时 10 s，超时杀整个 fastboot 进程组并输出恢复提示（杀挂起 fastboot、长按电源+音量下 10–15 s 重进 fastboot、未写闪存）。日志始终写绝对路径（默认 `<root>/artifacts/logs/ram-boot-<UTC>.log`，mode 0600；相对 `--log-out` 按调用 cwd 绝对化），终端/日志/JSON 对 `serialno`/serial 与 MAC 脱敏，不打印 `fastboot devices` 原始行；`--json` 输出 `ok`/`mode=ram-only`/镜像 size+sha256/`header_version`/`page_size`/`board_boot_size_bytes`/回退记录/`fastboot_rc`/`timed_out`/`okay_seen`/脱敏 `fastboot_output`/绝对 `log`/`error`。**真机 `fastboot boot` 未在本任务执行**（留 T-M1-16 用户确认后 RAM 验证）。
  - `logs`：监听 USB CDC-ECM UDP 5140，写入日志的路径按调用 cwd 解析为绝对路径并打印；受 `--duration` 限制，无报文超时返回非零并提示检查 ECM/日志源。
  - `ssh`：USB ECM SSH 优先、Wi-Fi SSH 回退；仅 OpenSSH 连接失败（rc=255）或超时回退，连通后远端命令非零退出不重复执行；默认命令超时 10 s、ConnectTimeout 5 s（可由 `--command-timeout`/`--connect-timeout` 覆盖）。
  - RAM 启动前置条件与证据约定：镜像须先经 `boot/integrate.py`/`boot/pack` 生成并通过本地校验；运行前应存在有效回退索引与关键分区备份引用（`preflight` 检查）；`ram-boot` 日志与 `--json` 结果保存在调用指定的绝对路径（默认 `<root>/artifacts/logs/`，gitignored），供 T-M1-16 归档 `调试记录/<日期>-ram-boot/`；任何持久写入（`flash-boot` 等）不在本工具实现范围。
  - `overlay install|verify|rollback`（T-M2-15，对接 `runtime/transaction.py`）：必须显式指定 `--via local --local-root <dir>`（离线/夹具 root）或 `--via ssh`（显式 USB/Wi-Fi SSH 目标）；无 transport 直接报错且不连接。`install`/`rollback` 为写操作，缺 `--confirm` 直接非零退出、不发起 SSH/不改文件；`--dry-run` 只做本地包校验/计划，不连接不写入。SSH 路径把固定 bootstrap、`runtime/{remote_agent,build,transaction}.py` 与覆盖包经 stdin 流式 USTAR 送入远端（远端仅用 Python 标准库 `LocalTransport("/")` 调事务引擎，输出固定前缀 JSON），不拼 shell、不落密钥/不传私有路径；连接失败/超时/非零不自动重试，超时杀进程组并给恢复提示（未写闪存），远端输出中的 serial/MAC 噪声不回显。真机 SSH overlay 尚未执行（留 T-M2-16）。
  - `shot`：`--dry-run` 只输出计划不连接；实际运行要求显式 SSH 目标，写固定远端命令 `/usr/local/bin/sweetshot` 输出到绝对 0600 文件并回显 size/sha256，空输出/非零/超时均非零失败；软件截图在 GPU 直拷模式可能读旧扫描缓冲，视觉仍以摄像头抓帧为准（`sweetshot` 用户态工具本仓尚未构建，归 T-M2-11）。
  - `reboot`：`normal`/`poweroff` 映射固定远端命令 `/sbin/reboot`、`/sbin/halt`，必须 `--confirm`，不支持自动重试；`bootloader`/`recovery` 目前无已验证设备侧机制，明确非零报错且不改状态；`--dry-run` 不连接；SSH rc=255（传输关闭）视为已接受重启并注明，超时非零并提示检查重连（未重试/未写闪存）；始终不调用 fastboot。
  - `smoke`：从 profile/board/subsystem manifest 构建确定性检查矩阵；默认/`--dry-run` 不连接不写文件；`--via-ssh` 才执行只读健康标记探针（`cat /private/var/tmp/raphael-boot-healthy`），仅输出安全投影字段并把 `evidence.json`（mode 0600）写入 `--out`（默认 `<root>/artifacts/smoke/<profile>/`）；标记非 ok/探针失败/超时为非零失败。
  - 红线：不 flash/erase/format/reboot（fastboot 守卫不变），不执行 `oem lock`/`fetch`；`fastboot getvar all` 仍仅重定向绝对 0600 文件不接管道。测试用本地 mock fastboot/ssh/loopback UDP/synthetic boot 镜像/夹具 root/payload fixture（`tests/test_device_tool.py` 35 项 + `tests/test_device_ops.py` 12 项，含缺确认/无写守卫/超时/脱敏/无重试/mutation），不访问真机/网络/私有输入。

## 7. Userland 构建工具链与方案 B macOS CI（T-M2-10 / T-M2-19）

- **用户决策（2026-12-30）**：采用**方案 B**——macOS CI runner（`macos-15-intel`）
  使用 Xcode iPhoneOS SDK 构建真实 arm64e/iOS 用户态 Mach-O/ dylib；T-M2-19 已在
  `.github/workflows/userland.yml` 落地并验证。Apple SDK 只在 runner 使用，
  不提交、不分发；本机 Linux 不能使用 `--xcode-sdk`。
- 工具链 pin（`pins/tooling.toml [userland_toolchain]`）：`status="ready"`、
  `target_triple="arm64e-apple-ios18.0"`、`target_arch="arm64e"`、
  `min_os_version="18.0"`、`ldid -Cadhoc`、禁预编译目标二进制；
  `macos_runner="macos-15-intel"`、`macos_runner_mode="xcode-iphoneos-sdk"`、
  `macos_runner_linker="xcode-ld"`、`macos_runner_ldid_asset="macosx_x86_64"`。
- 签名器 asset pin：
  - Linux x86_64：`pins/tooling.toml [ldid]`（`v2.1.5-procursus8`，3,785,216 B
    `d7d8c8b0…`，AGPL-3.0，本机 `~/.local/bin/ldid`）；
  - macOS x86_64：`pins/tooling.toml [ldid.macosx_x86_64]`（同 tag/commit，
    `ldid_macosx_x86_64`，3,234,544 B
    `d15baf446b7908b202210f3d852e8ba794c6fba4d7f83fe55f9db89b2a2ff9f6`，
    AGPL-3.0，2026-12-30 下载核验；workflow 每次按 pin 校验后放入 gitignored
    `inputs/userland/toolchain/ldid_macosx_x86_64`）。
- 方案 B 入口（CI 与本地 macOS 同款）：
  ```sh
  ./tools/build userland --xcode-sdk \
    --ldid inputs/userland/toolchain/ldid_macosx_x86_64 \
    --manifest userland/examples/targets.toml \
    --output artifacts/userland-ci/run1
  ./tools/build userland --verify artifacts/userland-ci/run1
  ```
  - `--xcode-sdk` 仅 macOS（`darwin`）：通过固定 `/usr/bin/xcrun`（或显式
    `--xcrun`/`RAPHAEL_USERLAND_XCRUN`/配置 `xcrun`）执行
    `xcrun --sdk iphoneos --show-sdk-path`、`--find clang`、`--find ld`；
    SDK 校验 `SDKSettings.json`（`CanonicalName=iphoneos*`，拒绝
    simulator/macOS、`Version`）、`usr/include/`、`usr/lib/libSystem.tbd`；
    缺 SDK/非 macOS/缺工具明确失败且不产半成品；不搜索 PATH。
  - 编译/链接参数：`--target=arm64e-apple-ios18.0 -isysroot <sdk>
    -miphoneos-version-min=18.0`；链接 Xcode `ld -arch arm64e
    -platform_version ios 18.0 <sdk Version> -syslibroot <sdk> ... -lSystem`；
    签名 `ldid -Cadhoc -S<entitlements>|-S`；校验 Mach-O 类型/CPU subtype
    （arm64e=2）/`LC_CODE_SIGNATURE`/CodeDirectory `CS_ADHOC (0x2)`/嵌入
    entitlements 与源 plist 一致；manifest 记录工具（含 xcrun）哈希与 SDK
    canonical/version（无绝对路径/私有值）。
- 方案 A（显式本地 SDK，仍支持）：配置默认 gitignored
  `inputs/userland/toolchain.toml`（`schema_version=1`；可选 `mode="explicit"`
  或 `mode="xcode"`；字段 `clang`、`ld64_lld`、`ldid`、`sdk_root`、`xcrun`），
  也可用 `--toolchain-config`、`--clang/--ld64-lld/--ldid/--sdk-root`、
  `RAPHAEL_USERLAND_TOOLCHAIN_CONFIG`/`RAPHAEL_USERLAND_{CLANG,LD64_LLD,LDID,SDK_ROOT}`
  （CLI > 环境变量 > 配置）；仓库内配置/工具/SDK 只允许位于 gitignored
  `inputs/`；显式模式固定 LLVM 19.1.0 `clang`/`ld64.lld` + Linux `ldid`；缺
  本地 SDK 时 `tools/build userland --check` 明确失败。
- `.github/workflows/userland.yml`：`macos-15-intel`（push 覆盖
  `userland/**`、`tools/build`、`pins/tooling.toml`、`pins/gpu-userland.toml`、
  workflow 及 `workflow_dispatch`；concurrency）；记录 Xcode/SDK、运行
  `tests/test_userland_toolchain.py`/`test_userland_ci.py`/`test_pins.py`、按 pin
  校验下载 ldid macOS、构建 examples 两次并 `diff -r` 验证确定性、`--verify`
  校验 Mach-O/签名/manifest、上传 `userland-examples` artifact（不含 SDK/私有）。
- 合成样例 `userland/examples/`（SPDX 完整）：`hello-example`（`MH_EXECUTE` +
  entitlements）/ `libexample.dylib`（`MH_DYLIB`）；不实现 T-M2-02/11/12 具体
  工具或 Safari 修复。未测：真机 AMFI/entitlements/PAC/dyld 执行（T-M2-16）。
- 已验证（2026-12-30）：macOS CI run `52605702062` 成功（`macos-15-intel`，Xcode
  16.4/16F6，SDK `iphoneos18.5`/`18.5`，min iOS 18.0，ldid `v2.1.5-procursus8`
  `-Cadhoc`）；artifact `userland-examples`：`bin/hello-example` 50,656 B sha256
  `201258ac2ec678ee6c6a97763b914e6d6d7e451af1b8fad276de062f056d2b17`、
  `lib/libexample.dylib` 33,536 B sha256
  `9513474b31a6043026dee7ac8971b24e2568ae8b742aed046a97beff1c356fdd`、
  `manifest.json` 3,467 B sha256
  `46bbbf602bfece1bea945ca6ce9b147ababe91fbbbf510c6c4e55864092a87ac`；`file`
  确认 Mach-O 64-bit arm64e (caps: PAC00) executable/dylib，CodeDirectory
  flags=0x2(adhoc)/`LC_CODE_SIGNATURE`/hello 嵌入 entitlements 校验通过，run1/run2
  字节一致；证据 `调试记录/2026-12-30-tm2-19-userland-ci/`。
- 文档：`userland/README.md`（schema/模式/构建/校验/测试）、
  `userland/TOOLCHAIN.md`（pin 核验、方案 B 决策/步骤/局限）、
  `tests/test_userland_toolchain.py`、`tests/test_userland_ci.py`。

### 7.1 Userland 基础工具 T-M2-11

- 源码/契约：`userland/tools/{common,fbsopen,sbswake,sweettouch,sweetreboot,sweetdhcp}/`、`userland/tools/entitlements/*.plist`、`userland/targets.toml`、`userland/tools/README.md`；旧工作区记录只作线索，五项工具行为契约/证据/未测项见该 README。
- 主机测试：`./userland/tools/tests/run_tests.sh /tmp/raphael-tools-host`（180 checks，C11 `-Wall -Wextra -Werror`）与 `python3 -m unittest tests/test_userland_tools.py -v`（6 项：manifest/entitlements/source hygiene/workflow/mutation + fake toolchain 构建/签名/verify/篡改拒绝），均在 `./tools/check` 中执行；不依赖 SDK/网络/真机/私有输入。
- macOS 方案 B 构建（`.github/workflows/userland.yml` 在 examples 之后追加）：
  ```sh
  ./tools/build userland --xcode-sdk \
    --ldid inputs/userland/toolchain/ldid_macosx_x86_64 \
    --manifest userland/targets.toml \
    --output artifacts/userland-tools-ci/run1
  ./tools/build userland --verify artifacts/userland-tools-ci/run1
  ```
  workflow 双构建 run1/run2、`diff -r` 确定性、`--verify` 校验 Mach-O arm64e/`CS_ADHOC`/嵌入 entitlements，打印 sha256/manifest 并上传 `userland-tools` artifact（`bin/{fbsopen,sbswake,sweettouch,sweetreboot,sweetdhcp}` + `manifest.json`；产物不入库）。
- 已验证（2026-12-30）：macOS `userland.yml` CI run `52610792708` 成功（`macos-15-intel`，Xcode 16.4/16F6，SDK `iphoneos18.5`，ldid `v2.1.5-procursus8 -Cadhoc`）；artifact `userland-tools`：五个 `MH_EXECUTE` arm64e (caps: PAC00) + `manifest.json` 9,056 B sha256 `bf7a57bfb621f2a7fed92d42e04c0b575082e18893783e6d09a8141c183b4061`，双构建 `diff -r` 字节一致，`--verify` 校验 `LC_CODE_SIGNATURE`/CodeDirectory flags `0x2`(adhoc)/嵌入 entitlements 通过；`fbsopen` 51,680 B `c6ec5e05…`、`sbswake` 51,216 B `32e8657d…`、`sweettouch` 51,648 B `da65dc77…`、`sweetreboot` 51,440 B `bcfb6f77…`、`sweetdhcp` 52,128 B `1239796b…`；证据 `调试记录/2026-12-30-tm2-11-userland-tools/`。
- 未测/遗留：真机 AMFI/entitlements/五个工具运行行为与 `sweetreboot` 的 `kern.sweet_reboot_mode` 内核接口/sweettouch HID responder 待 T-M2-16/后续内核任务；未加入 runtime overlay。

### 7.2 Safari/WebContent 修复 T-M2-12

- 源码/契约：`userland/safari/{README.md,wrapper,nojit,inject,entitlements,tests}/`；旧工作区结论只作线索（容器 URL nil / `JSC_useJIT`/`JavaScriptCoreUseJIT` / execve 改变 `pidversion`），仓内重新写清机制与待验证项；不提交 Apple 原版二进制或原始 entitlements。
- 主机测试：`./userland/safari/tests/run_tests.sh`（即 `python3 -m unittest tests/test_userland_safari.py -v`），覆盖 wrapper 容器解析、NoJIT constructor 环境与 mutation、合成 Mach-O 注入/签名/check/失败原子性与 mutation、manifest/workflow 与 fake toolchain `sign_identifier` 校验；接入 `./tools/check`。
- macOS 方案 B 构建（`userland.yml` 同一 `userland/targets.toml` 双构建流程）：新增目标 `mobilesafari-wrapper`（`bin/MobileSafari.wrapper`，`sign_identifier=com.apple.mobilesafari`）、`sweet-nojit`（`lib/libSweetNoJIT.dylib`，install name `/usr/lib/libSweetNoJIT.dylib`）、`sweetinject`（`bin/sweetinject`）；workflow 打印三产物 sha256 并上传 `userland-safari` artifact（含 `manifest.json`）。`userland/build_framework.py` 的可选 `sign_identifier` 通过 `ldid -I<id>` 设置并在 `--verify` 中比对 CodeDirectory identifier。真实签名产物不入库；真机替换/AMFI 验证留 T-M2-16。
- 已验证（2026-12-30）：macOS `userland.yml` CI run `52616987733` 成功（Xcode 16.4/16F6、SDK `iphoneos18.5`、ldid `v2.1.5-procursus8 -Cadhoc`）；artifact `userland-safari`：`bin/MobileSafari.wrapper` 52,272 B `f11bd1a1…`、`lib/libSweetNoJIT.dylib` 50,160 B `e209b1c5…`、`bin/sweetinject` 52,720 B `7dd88406…`、`manifest.json` 13,834 B `bc32774f…`；三产物 `file` 为 Mach-O 64-bit arm64e (caps: PAC00)，flags `0x2`(adhoc)/wrapper identifier `com.apple.mobilesafari`/嵌入 entitlements 校验通过、libSweetNoJIT 无 entitlements，run1/run2 `diff -r` 字节一致、`--verify` 8 targets OK；证据 `调试记录/2026-12-30-tm2-12-userland-safari/`。


## 8. Recovery 诊断载荷构建（T-M2-02，方案 B macOS CI）

- 入口：`python3 image/recovery/build.py check|build|verify --root . ...` 或
  `./tools/build recovery [--check | --verify DIR | build flags]`；输出默认
  gitignored `artifacts/recovery/<version>/`（`payload/` +
  `raphael-recovery-<version>.tar` + `manifest.json`），失败原子清理不留
  半成品，不打印/不记录 authorized_keys 原文。
- 输入：Dropbear 2024.86 pin 归档缓存 `research/inputs/releases/DROPBEAR_2024.86`
  （`./tools/fetch-inputs --fetch` 会按 `pins/tooling.toml [dropbear]` 校验
  size/sha256；本机如需代理设置 `https_proxy`）、`pins/tooling.toml [ldid]`
  与 `[userland_toolchain]`、本机 gitignored 授权公钥（默认
  `inputs/recovery/authorized_keys` 或 `--authorized-keys`，仅 `ssh-ed25519`
  标准行）、`image/recovery/patches/` 元数据。
- 本机 Linux：用显式模式 + 测试/fake 工具链运行 `./tools/check` 主机测试；
  真实 arm64e/iOS Mach-O 构建需 macOS 方案 B（Xcode iPhoneOS SDK）：
  ```sh
  # macOS runner 同款（先按 pin 下载校验 ldid_macosx_x86_64 到 inputs/）
  ./tools/fetch-inputs --fetch    # 拉取 Dropbear pin 归档
  ./tools/build recovery --xcode-sdk \
    --ldid inputs/userland/toolchain/ldid_macosx_x86_64 \
    --authorized-keys inputs/recovery/authorized_keys \
    --output artifacts/recovery-ci/run1
  ./tools/build recovery --verify artifacts/recovery-ci/run1
  ```
  `.github/workflows/recovery.yml`（`macos-15-intel`，push 覆盖
  `image/recovery/**`/header/pins/tools/tests/workflow + `workflow_dispatch`）
  自动下载校验 Dropbear archive 与 pinned ldid、生成合成/gitignored
  authorized_keys fixture、双构建/verify/`diff -r`、打印 manifest 与产物
  sha256 并上传 `recovery-payload` artifact；artifacts/inputs 不入库。
- 已验证（2026-12-30）：macOS CI `.github/workflows/recovery.yml` run `52627729806` 成功（`macos-15-intel`/Xcode 16.4/16F6/SDK `iphoneos18.5`/ldid `v2.1.5-procursus8 -Cadhoc`/arm64e），run1/run2 `diff -r` 字节一致、`--verify` OK，artifact `recovery-payload`（init 53,168 B `9817616e…`、dropbear 293,024 B `6d125cf9…` 均 Mach-O arm64e PAC00、tar 358,400 B `e731bef7…`、manifest `75d20bd4…`）；证据 `调试记录/2026-12-30-tm2-02-recovery/` 与 `docs/STATUS.md` T-M2-02 段。真机系留/AMFI/SSH/网络
  验证不在主机步骤内（T-M2-16）。
