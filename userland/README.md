# userland 构建框架（T-M2-10 / T-M2-19 / T-M2-12）

本目录存放 iOS 18 / arm64e 用户态原生组件（HAL、插件、工具、dylib）的源码与
统一宿主构建框架。**工具链 pin、构建框架、签名校验与主机测试已落地；用户已选择
方案 B（macOS CI runner Xcode iPhoneOS SDK）**，T-M2-19 已在
`.github/workflows/userland.yml` 上用合成样例验证真实 arm64e Mach-O
可执行/dylib 的确定性构建、`ldid -Cadhoc` + entitlements 签名、Mach-O 校验与
artifact 上传。T-M2-11 已实现五个基础工具源码/纯逻辑/host tests/entitlements
与 `userland/targets.toml` 条目（见 `userland/tools/README.md`），并通过同一
macOS CI workflow 构建/校验/上传 `userland-tools` artifact（实现完成待主控
验收）；T-M2-12 已实现 Safari 容器 URL wrapper、WebContent NoJIT dylib 与
Mach-O 注入/签名工具源码/host tests/entitlements，并在 `userland/targets.toml`
登记、由同一 CI 构建/校验/上传 `userland-safari` artifact（见
`userland/safari/README.md`，实现完成待主控验收）；recovery 载荷已由 T-M2-02 实现（`image/recovery/` + `.github/workflows/recovery.yml`，
见 `image/recovery/README.md`）。

## 当前状态（方案 B 已选）

- 工具链 pin（`pins/tooling.toml [userland_toolchain]`）：
  - 目标：`arm64e-apple-ios18.0`、`target_arch=arm64e`、`min_os_version=18.0`、
    固定 `ldid -Cadhoc` 签名（可选 plist entitlements）、禁止预编译目标二进制；
  - 显式本地模式：LLVM `19.1.0` `clang` + `ld64.lld`
    （`pins/gpu-userland.toml [llvm]`）+ Linux `ldid`
    （`pins/tooling.toml [ldid]`）+ 本机 gitignored iPhoneOS SDK；
  - 方案 B 模式（`--xcode-sdk`，仅 macOS）：Xcode iPhoneOS SDK/clang/ld 由
    `xcrun --sdk iphoneos --show-sdk-path` / `--find clang` / `--find ld`
    解析（可显式 `--xcrun`）；`ldid` 使用按 pin 校验下载的 macOS x86_64 资产
    `ldid_macosx_x86_64`（`pins/tooling.toml [ldid.macosx_x86_64]`，sha256/size
    固定，AGPL-3.0，仅构建工具）。
- 本机 Linux 上 `--xcode-sdk` 明确失败（要求 macOS/darwin），且不会搜索 PATH 或
  伪造产物；本地真实构建仍可用显式模式 + gitignored SDK（见
  [`TOOLCHAIN.md`](TOOLCHAIN.md)）。Apple SDK 不入库、不分发；Xcode/SDK 版本
  与工具哈希记录在每个 `manifest.json`，workflow 固定 runner `macos-15-intel`。
- 已验证（2026-12-30）：`.github/workflows/userland.yml` run `52605702062` 在
  Xcode 16.4/16F6、SDK `iphoneos18.5` 上构建 `userland/examples/` 真实
  `hello-example`（50,656 B sha256 `201258ac…`）与 `libexample.dylib`
  （33,536 B sha256 `9513474b…`），`manifest.json` sha256 `46bbbf60…`，两次
  构建字节一致，artifact `userland-examples` 已上传；证据
  `调试记录/2026-12-30-tm2-19-userland-ci/`。

## 入口

```sh
tools/build userland --check
tools/build userland --manifest userland/targets.toml --output artifacts/userland/0.1.0
# macOS 方案 B（CI 同款；先按 pin 校验 ldid macOS 资产）：
tools/build userland --xcode-sdk --ldid inputs/userland/toolchain/ldid_macosx_x86_64 \
  --manifest userland/examples/targets.toml --output artifacts/userland-examples/0.1.0
tools/build userland --verify artifacts/userland-examples/0.1.0
python3 userland/build_framework.py build --root . --manifest <manifest.toml> \
  --toolchain-config inputs/userland/toolchain.toml
```

- 默认输出目录：gitignored `artifacts/userland/<version>/`；显式 `--output`
  若在仓库内必须位于 `artifacts/` 下（仓库外路径也允许），否则拒绝。
- 默认目标清单：`userland/targets.toml`（T-M2-11 已加入 `fbsopen`、`sbswake`、
  `sweettouch`、`sweetreboot`、`sweetdhcp` 五个 executable 目标；T-M2-12 已加入
  `mobilesafari-wrapper` executable、`sweet-nojit` dylib、`sweetinject`
  executable 三个目标；可选 `sign_identifier` 字段经 `ldid -I` 固定签名标识并在
  manifest 校验 CodeDirectory identifier）。
- 默认本机配置：`inputs/userland/toolchain.toml`（gitignored）；也可用
  `--toolchain-config`、CLI 参数或环境变量显式指定。仓库内工具/SDK/配置文件
  只允许位于 gitignored `inputs/` 下，否则拒绝（防止把未固定二进制或私有 SDK
  误入库）。

### 工具链配置（本机 gitignored，不入库）

```toml
# inputs/userland/toolchain.toml（示例；路径可为绝对路径或相对仓库根）
schema_version = 1
mode = "explicit"          # 可选：explicit（默认）| xcode（仅 macOS）
clang = "/path/to/clang"
ld64_lld = "/path/to/ld64.lld"
ldid = "/path/to/ldid"
sdk_root = "inputs/userland/iPhoneOS.sdk"
# 方案 B 可改为：xcode = "inputs/userland/toolchain/xcrun"（仅 macOS，可用 --xcode-sdk 覆盖）
```

- 优先级：CLI 参数 > 环境变量 > 配置文件：
  - `RAPHAEL_USERLAND_TOOLCHAIN_CONFIG`（配置文件路径）
  - `RAPHAEL_USERLAND_CLANG`、`RAPHAEL_USERLAND_LD64_LLD`、
    `RAPHAEL_USERLAND_LDID`、`RAPHAEL_USERLAND_SDK_ROOT`、
    `RAPHAEL_USERLAND_XCRUN`（方案 B）
- 框架**不搜索 PATH**：所有工具必须是显式配置的可执行文件路径（方案 B 仅通过
  macOS 固定 `/usr/bin/xcrun` 或显式 `--xcrun` 查询 Xcode 工具）；子进程使用
  固定环境（`LC_ALL=C`、`TZ=UTC`、`SOURCE_DATE_EPOCH=0`、`ZERO_AR_DATE=1`，
  方案 B 透传 `DEVELOPER_DIR`）且不使用 shell。
- SDK 校验：目录存在，`SDKSettings.json` 为带 `CanonicalName`（`iphoneos...`，
  拒绝 simulator/macOS）和 `Version` 的 JSON，且存在 `usr/include` 与
  `usr/lib/libSystem.tbd`。显式模式要求 `clang`/`ld64_lld`/`ldid`/`sdk_root`；
  方案 B `--xcode-sdk` 只接受 macOS host（由 xcrun 解析 SDK/clang/ld），并要求
  显式 `ldid`（或配置/环境提供），与显式 `--clang/--ld64-lld/--sdk-root` 冲突时
  明确报错；缺少 xcrun/SDK/工具或非 macOS 均失败且不产生输出。

## 目标清单 schema（`userland/targets.toml`；样例 `userland/examples/targets.toml`）

```toml
schema_version = 1

[[target]]
name = "example-tool"                 # 唯一、安全标识
kind = "executable"                   # executable | dylib
sources = ["userland/tools/example.c"] # 仓库内公开 .c/.m/.S/.s 源文件
include_dirs = ["userland/tools/include"] # 可选，仓库内公开目录
cflags = []                           # 可选附加编译参数（不得覆盖 -o/-c/-S/-E 等）
ldflags = []                          # 可选附加链接参数（不得覆盖框架控制参数）
entitlements = "userland/entitlements/example.plist" # 可选，非空 dict plist
output = "bin/example-tool"           # 相对输出路径（dylib 必须以 .dylib 结尾）
# install_name = "@rpath/libExample.dylib" # dylib 必填；executable 禁止

[[target]]
name = "example-dylib"
kind = "dylib"
sources = ["userland/dylib/libExample.c"]
output = "lib/libExample.dylib"
install_name = "@rpath/libExample.dylib"
```

校验规则（全部前置、失败不产半成品）：

- 拒绝未知字段/顶格键、重复 target 名/输出路径、路径穿越、绝对路径、符号链接
  逃逸、`inputs/` 私有文件与 lock 文件、非源码后缀（禁止 `.o`/`.a`/`.dylib`
  等预编译输入）、非法 entitlements（非 plist、根非 dict、空 dict、不支持类型）。
- dylib 必须提供合法 `install_name`（`@rpath/`、`@executable_path/`、
  `@loader_path/` 或绝对路径）；executable 不接受 `install_name`。

## 构建与签名流程

对每个 target（按 name 排序）：

1. `clang --target=<pin target_triple> -isysroot <sdk>
   -miphoneos-version-min=<pin min_os_version> [-std=c11] -O2 -fPIC -fno-ident
   -ffile-prefix-map=<repo>=. -fdebug-compilation-dir=. <cflags>
   -I<include_dirs> -c <repo-relative-source> -o <obj>`；
2. 链接：显式模式 `ld64.lld` / 方案 B Xcode `ld`，参数
   `-arch <pin arch> -platform_version ios <pin min_os_version> <sdk Version>
   -syslibroot <sdk> -o <output>` + `-dylib -install_name ...` 或 `-e _main`
   + `<ldflags>` + objects + `-lSystem`；
3. 校验链接产物为 thin 64-bit LE Mach-O、`cputype = ARM64`、`cpusubtype` 与
   `target_arch` 匹配（arm64e=2）、filetype 匹配 `MH_EXECUTE`/`MH_DYLIB`；
4. **签名**：`ldid -Cadhoc`；有 entitlements 时传 `-S<entitlements-path>`（必须
   附着；`ldid` 将分离的 `-S file` 视为待签名输入），无 entitlements 时传
   `-S` 后跟目标；签名后重新解析 Mach-O：要求唯一且范围合法的
   `LC_CODE_SIGNATURE`；SuperBlob/CodeDirectory 必须存在且 flags 含
   `CS_ADHOC (0x2)`；有 entitlements 时必须嵌入 `0xfade7171` slot 且 plist 与
   源一致，无 entitlements 时不得出现该 slot；
5. 生成确定性 `manifest.json`（无时间戳/绝对路径/私有路径；记录 pin 文件哈希、
   target triple、SDK canonical name/version、`toolchain.mode`
   （`explicit`/`xcode`）、`linker`（`ld64.lld`/`xcode-ld`）、工具/xcrun
   SHA-256、每源文件哈希、entitlements 哈希、Mach-O 身份、未签名/签名哈希、
   签名标志、code-signature 范围与 `code_directory_flags`/`adhoc`/嵌入
   entitlements SHA-256）；`--verify` 可独立重算哈希/解析 Mach-O/签名并校验
   manifest；
6. 全 target 成功后在输出父目录临时目录写完并原子替换目标目录；任何一步失败
   清理临时目录、保留已有完整输出（若存在），不发布半成品。

已发布的 `manifest.json` schema v1 可供 T-M2-13 runtime overlay 与 T-M2-15
release manifest 引用；产物必须在 gitignored `artifacts/` 或仓库外。

## 测试与验证

- `tests/test_userland_toolchain.py`：fake/mock 工具链 fixture（合成 clang /
  ld64.lld / ldid / xcrun 脚本 + 合成 Mach-O 头/load command/签名 SuperBlob +
  假 SDK 目录）覆盖：pin 完整性/引用/坏 pin、缺配置/缺工具/缺 SDK、配置与路径
  约束、PATH 投毒不被调用、executable/dylib 双次构建字节一致、entitlements/
  签名步骤与失败注入（含 bad-flags、缺失/错配/多余 entitlements、坏 SuperBlob）、
  无签名/坏签名/截断 Mach-O/错误 cpusubtype 拒绝、无效 manifest/输入/预编译源
  拒绝、失败无半成品且保留旧输出、`tools/build userland` CLI、`--verify` 篡改
  负例、方案 B `--xcode-sdk`（仅 macOS、xcrun 解析、缺/坏 SDK/xcrun/ldid 失败、
  参数透传、manifest mode/工具哈希、确定性）与 mutation。
- `tests/test_userland_ci.py`：workflow 静态策略校验（runner/触发/并发/pin
  ldid 下载校验/`--xcode-sdk`/`--verify`/确定性 diff/artifact 上传，禁止路径与
  操作 mutation）、`userland/examples/` 合成样例源码 SPDX/无预编译输入/manifest
  校验、macOS ldid pin 与方案 B 文档一致性。
- `.github/workflows/userland.yml` 在 `macos-15-intel` 上实际构建
  `userland/examples/targets.toml` 两次、验证字节一致并上传 `userland-examples`。
- `./tools/check` 自动运行；主机测试不依赖真实 SDK、网络、真机或私有输入。

## T-M2-11 基础工具（userland/tools + userland/targets.toml）

源码、逐工具行为契约/证据/待取证项见 [`tools/README.md`](tools/README.md)。
五个工具均拆分为可移植 C11 core（参数解析/协议编码/事件计划/错误映射，Linux
主机 `./tools/check` 覆盖）与只通过 `dlopen`/`dlsym`/`sysctlbyname` 接入的薄
iOS glue（不包含 Apple 私有头）：

| 工具 | output | entitlements | 说明 |
| --- | --- | --- | --- |
| `fbsopen` | `bin/fbsopen` | `tools/entitlements/fbsopen.plist` | FrontBoardServices 解锁+前台打开请求（异步完成不观察） |
| `sbswake` | `bin/sbswake` | `tools/entitlements/sbswake.plist` | SBS 锁屏状态查询 + 可选 `u` undim |
| `sweettouch` | `bin/sweettouch` | `tools/entitlements/sweettouch.plist` | 375×812 逻辑坐标 tap/swipe 计划 + IOHID 动态 digitizer 事件 |
| `sweetreboot` | `bin/sweetreboot` | `tools/entitlements/sweetreboot.plist` | `normal/bootloader/recovery/fastboot`→`kern.sweet_reboot_mode` + reboot(0)；新内核缺该 sysctl 时明确失败 |
| `sweetdhcp` | `bin/sweetdhcp` | `tools/entitlements/sweetdhcp.plist` | IPConfiguration MIB 20011 MIG 请求/bplist/响应解析 + RFC 2131 DHCPv4 可移植 codec |

入口与验证：

```sh
./userland/tools/tests/run_tests.sh /tmp/raphael-tools-host   # C11 host tests (180 checks)
python3 -m unittest tests/test_userland_tools.py -v           # manifest/entitlements/CICD/mutations + fake toolchain
./tools/build userland --xcode-sdk \
  --ldid inputs/userland/toolchain/ldid_macosx_x86_64 \
  --manifest userland/targets.toml --output artifacts/userland-tools-ci/run1
./tools/build userland --verify artifacts/userland-tools-ci/run1
```

`.github/workflows/userland.yml` 在示例构建之后追加 tools 双构建、`--verify`、
`diff -r` 确定性、sha256/manifest 输出与 `userland-tools` artifact 上传。
构建产物不入库；真机安装/AMFI/行为验证归 T-M2-16，overlay 集成留后续任务。

已验证（2026-12-30，macOS CI run `52610792708` 成功，Xcode 16.4/16F6、SDK
`iphoneos18.5`、arm64e/`-miphoneos-version-min=18.0`、ldid
`v2.1.5-procursus8 -Cadhoc`）：artifact `userland-tools` 五个 executable 均为
Mach-O 64-bit arm64e (caps: PAC00)、`LC_CODE_SIGNATURE`/CodeDirectory flags
`0x2`(adhoc)/嵌入 entitlements 校验通过，run1/run2 `diff -r` 字节一致：
`fbsopen` 51,680 B sha256 `c6ec5e0571173234342ded44f3a54db2acc007ad311b34592bf9a5fe95148538`、
`sbswake` 51,216 B sha256 `32e8657dad95d46e0f3eff4200305585704bb1b294bc0817610739b09a8554b4`、
`sweettouch` 51,648 B sha256 `da65dc7710fd2ab9493db9e724df0dbcfa3e6df6cc7dd96f3786da11bba98359`、
`sweetreboot` 51,440 B sha256 `bcfb6f7773d428fa4852ed48282800faf66d55c4311c3b2ff11f9bfe3b106ba7`、
`sweetdhcp` 52,128 B sha256 `1239796b1bd3898cdd98f673de22b4c31c09b795feb10cd5ef185411bc03d7b7`、
`manifest.json` 9,056 B sha256 `bf7a57bfb621f2a7fed92d42e04c0b575082e18893783e6d09a8141c183b4061`；
证据 `调试记录/2026-12-30-tm2-11-userland-tools/`。

## T-M2-12 Safari/WebContent 修复（userland/safari + userland/targets.toml）

源码、根因/机制说明、证据与未测项见 [`safari/README.md`](safari/README.md)。
三目标全部从源码构建并 `ldid -Cadhoc` 签名：

| 目标 | output | 签名/说明 |
| --- | --- | --- |
| `mobilesafari-wrapper` | `bin/MobileSafari.wrapper` | `ldid -Cadhoc -Icom.apple.mobilesafari -S...`；`NSFileManager` 三个容器 URL 方法 swizzle + `MobileSafariUIMain`，不 execve |
| `sweet-nojit` | `lib/libSweetNoJIT.dylib` | install_name `/usr/lib/libSweetNoJIT.dylib`；constructor 设 `JSC_useJIT=0` / `JavaScriptCoreUseJIT=0` |
| `sweetinject` | `bin/sweetinject` | `LC_LOAD_DYLIB` 注入/校验工具；绑定 `ldid -Cadhoc -I<id> -S<ents>`，原子写，失败不改输出 |

- 根因证据以仓内 `userland/safari/README.md` 重新写清（旧工作区记录仅作线索，
  不复制旧仓代码/脚本/二进制/dylib）；不提交 Apple 原版二进制或 Apple 原始
  entitlements；CI 基准最小 plist 仅用于构建/签名验证，真机部署需用本机原始
  entitlements 重签（T-M2-16）。
- 入口：

```sh
./userland/safari/tests/run_tests.sh
python3 -m unittest tests/test_userland_safari.py -v
./tools/build userland --xcode-sdk \
  --ldid inputs/userland/toolchain/ldid_macosx_x86_64 \
  --manifest userland/targets.toml --output artifacts/userland-tools-ci/run1
./tools/build userland --verify artifacts/userland-tools-ci/run1
```

`.github/workflows/userland.yml` 同一双构建/verify/diff 流程上传
`userland-safari` artifact（三产物 + manifest）；构建产物不入库，不在真机替换
系统文件（归 T-M2-16）。已验证（2026-12-30，macOS CI run `52616987733`）：
artifact `userland-safari` 三产物均为 Mach-O 64-bit arm64e (caps: PAC00)、
`CodeDirectory flags=0x2`(adhoc)、wrapper identifier
`com.apple.mobilesafari`/entitlements 校验通过、run1/run2 `diff -r` 字节一致：
`bin/MobileSafari.wrapper` 52,272 B `f11bd1a1f4caba1f466831bca1f7cf73c0b9d76c955369d2890bdea1f2c8075e`、
`lib/libSweetNoJIT.dylib` 50,160 B `e209b1c5233273bc7d504d63201ee663b157d76fb970f921860edd5ec26dd3f1`、
`bin/sweetinject` 52,720 B `7dd8840630138e49133a3f33f5165c2ee282c8e1dd5b8d936e2bd9fc29c9a3bd`、
`manifest.json` 13,834 B `bc32774f18eacdc2fb2bbae162d9621dc05a59791c1245dbab1ab4e06174b02a`；
证据 `调试记录/2026-12-30-tm2-12-userland-safari/`。

## 后续任务边界（方案 B 已解阻）

- **T-M2-02**：按 `docs/adr/0009-recovery-payload-abi.md` 构建 recovery
  init/脚本/Dropbear 源码与确定性 manifest；真实 Mach-O 构建走 macOS CI
  (`userland.yml` 模式) 或本机显式 SDK，不复制旧仓产物/预编译二进制。
- **T-M2-11**：已实现源码/纯逻辑/host tests/`userland/targets.toml`/
  entitlements，并通过本框架 + macOS CI 产出 `ldid -Cadhoc` 签名产物与
  manifest（实现完成待主控验收；见 `docs/STATUS.md`）。
- **T-M2-12**：已实现源码/纯逻辑/host tests/`sign_identifier` 支持与
  `userland-safari` CI 构建签名校验（实现完成待主控验收；见
  `docs/STATUS.md` 与 `safari/README.md`），真机替换/安装归 T-M2-16。
