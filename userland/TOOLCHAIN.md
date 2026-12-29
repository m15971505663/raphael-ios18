# Userland 工具链 pin、来源核验与方案 B（T-M2-10 / T-M2-19）

> 日期：2026-12-30
> 决策：**用户已选择方案 B（macOS CI runner Xcode iPhoneOS SDK）**。
> 状态：真实 arm64e/iOS Mach-O 可执行文件与 dylib 的 CI 构建/签名/校验链路
> 已落地并经 macOS CI 验证（`.github/workflows/userland.yml`，`macos-15-intel`；
> 2026-12-30 run `52605702062` 成功，Xcode 16.4/16F6、SDK `iphoneos18.5`、min
> iOS 18.0、ldid `v2.1.5-procursus8 -Cadhoc`；`hello-example` 50,656 B sha256
> `201258ac…`、`libexample.dylib` 33,536 B sha256 `9513474b…`、`manifest.json`
> 3,467 B sha256 `46bbbf60…`，两次构建字节一致，`file` 确认为 Mach-O 64-bit
> arm64e (caps: PAC00) executable/dylib，CodeDirectory flags=0x2/嵌入
> entitlements 校验通过）。本机 Linux 上的 `--xcode-sdk` 必须显式失败，显式本地
> 工具链仍可通过 gitignored SDK 配置使用。真机 AMFI/entitlements/PAC 行为仍待
> T-M2-16，不在本任务范围。

## 1. 需求与目标 ABI

- 目标：iOS 18.7.8、arm64e、Darwin 64-bit little-endian Mach-O 用户态可执行
  文件（`MH_EXECUTE`）与 dylib（`MH_DYLIB`），`ldid -Cadhoc` 签名 + 可选
  entitlements；对应 T-M2-02（recovery 载荷）、T-M2-11（基础工具）、
  T-M2-12（Safari/WebContent 修复）。目标清单可选 `sign_identifier` 字段经
  `ldid -I<id>` 固定 CodeDirectory identifier（构建后与 manifest/verify 校验
  一致）；`sweetinject` 注入工具同样接受并校验 `-I` 标识。
- pin（单一事实来源 `pins/tooling.toml [userland_toolchain]`）：
  `target_triple = "arm64e-apple-ios18.0"`、`target_arch = "arm64e"`、
  `min_os_version = "18.0"`、`signing_flags = ["-Cadhoc"]`、
  `prebuilt_target_binaries_allowed = false`、`sdk_private_input = true`。
- 约束：不提交/分发 Apple SDK、头文件、二进制或私有输入；不使用来源不明
  预编译产物；不复制旧仓代码/产物；主机测试不接触真机。

## 2. 已固定并核验的来源

| 组件 | 来源 pin | 核验结果 | 许可 |
| --- | --- | --- | --- |
| 编译器 `clang` + 链接器 `ld64.lld`（显式本地模式） | `pins/gpu-userland.toml [llvm]`：LLVM 19.1.0，tag `llvmorg-19.1.0`，commit `a4bf6cd7cfb1a1421ba92bca9d017b49936c55e4` | `git ls-remote` 确认 annotated tag `4adc0e42…` → commit；release 资产下载核验 sha256/size：`llvm-19.1.0.src.tar.xz` 67,815,252 B / `a8b141cb…`、`clang-19.1.0.src.tar.xz` 23,507,412 B / `03c3be44…`、`lld-19.1.0.src.tar.xz` 1,645,272 B / `8d125e75…`；`LICENSE.TXT` raw HTTP 200 | Apache-2.0 WITH LLVM-exception |
| 编译器/链接器/SDK（方案 B macOS CI） | Xcode 自带 `xcrun --sdk iphoneos`：`--show-sdk-path`、`--find clang`、`--find ld`；runner `macos-15-intel`（`pins/tooling.toml [[ci_runner]]`） | 不硬编码个人路径/私有值；运行时校验 `SDKSettings.json` 为 `iphoneos*` 设备 SDK（拒绝 simulator/macOS）、`Version`、`usr/include`、`usr/lib/libSystem.tbd`；manifest 记录 SDK canonical/version 与工具/SDK 相关工具 sha256（不含绝对路径）；无 SDK/非 macOS 明确失败 | Apple Xcode/SDK（仅 runner 使用，不提交仓库） |
| 签名器 `ldid`（Linux x86_64，显式本地模式） | `pins/tooling.toml [ldid]`：`ProcursusTeam/ldid v2.1.5-procursus8`，commit `18255c55405ab1702d8677bf42018eadc76e0b87`，`ldid_linux_x86_64` 3,785,216 B SHA-256 `d7d8c8b06ec913b2778e3e2e0306b5383e83fafe994a3f8acf25f4a525e2a9e9` | `git ls-remote` tag 指向该 commit；本机 `~/.local/bin/ldid` SHA-256 与 pin 一致；`COPYING` 为 AGPL-3.0；实测 minimal arm64e Mach-O 可签署并写入 flags=0x2(adhoc) 与 `LC_CODE_SIGNATURE` | AGPL-3.0 |
| 签名器 `ldid`（macOS x86_64，方案 B） | `pins/tooling.toml [ldid.macosx_x86_64]`：同 tag/commit 的 release 资产 `ldid_macosx_x86_64`，3,234,544 B SHA-256 `d15baf446b7908b202210f3d852e8ba794c6fba4d7f83fe55f9db89b2a2ff9f6` | 2026-12-30 通过 release URL 下载核验 `sha256sum`/size；`file` 为 Mach-O 64-bit x86_64 executable；`strings` 含 `v2.1.5-procursus8`；workflow 下载后再次按 pin 校验 size/sha256 并 `chmod 0755`，文件在 gitignored `inputs/` 不入库 | AGPL-3.0 |
| recovery sshd 来源 | `pins/tooling.toml [dropbear]`（T-M2-01） | 已有核验记录；T-M2-02 按方案 B workflow 模式构建 | MIT-style + public domain 等 |

## 3. 方案选择与操作步骤（方案 B 已选）

T-M2-10 评估了三种路径：**方案 A**（本机 gitignored `iPhoneOS.sdk` + 显式
`clang`/`ld64_lld`/`ldid`）仍保留支持；**方案 B**（macOS CI runner Xcode
iPhoneOS SDK）为用户 2026-12-30 选定方案，T-M2-19 落地并验证；方案 C（保持阻塞）
不再采用。评估并排除：Apple OSS Libc/dyld/cctools（仅组件源码不含完整
iPhoneOS SDK/框架 stub）、Darling（GPL-3.0 且面向 macOS）、未知来源预编译/
重分发 SDK（禁止）。

### 方案 B 操作步骤（CI 已封装）

1. `.github/workflows/userland.yml` 在 `macos-15-intel` 上执行（push 覆盖
   `userland/**`、`tools/build`、`pins/tooling.toml`、`pins/gpu-userland.toml`、
   workflow 本身，及 `workflow_dispatch`；带 concurrency）。
2. workflow 记录 `xcodebuild -version`、`xcrun --sdk iphoneos --show-sdk-path`
   与 `--show-sdk-version`，并从 `pins/tooling.toml [ldid.macosx_x86_64]`
   读取 `release_url`/`size`/`sha256`，下载 `ldid_macosx_x86_64` 到 gitignored
   `inputs/userland/toolchain/ldid_macosx_x86_64`，校验 size/sha256 后
   `chmod 0755`（不写入仓库）。
3. 构建：
   ```sh
   ./tools/build userland --xcode-sdk \
     --ldid inputs/userland/toolchain/ldid_macosx_x86_64 \
     --manifest userland/examples/targets.toml \
     --output artifacts/userland-ci/run1
   ```
   `--xcode-sdk` 仅允许 macOS；通过固定 `/usr/bin/xcrun`（或显式 `--xcrun`/
   `RAPHAEL_USERLAND_XCRUN`/配置 `xcrun`）执行
   `xcrun --sdk iphoneos --show-sdk-path`（以及 `--find clang`、`--find ld`），
   不搜索 PATH；`ldid` 仍必须显式提供（本机 gitignored/外部路径）。
4. 实际参数（`userland/build_framework.py`）：
   - 编译：`<xcode clang> --target=arm64e-apple-ios18.0 -isysroot <sdk>
     -miphoneos-version-min=18.0 [-std=c11] -O2 -fPIC -fno-ident
     -ffile-prefix-map=<repo>=. -fdebug-compilation-dir=. <cflags>
     -I<include_dirs> -c <repo-relative-source> -o <obj>`；
   - 链接（Xcode ld，方案 B）：`<xcode ld> -arch arm64e -platform_version ios
     18.0 <sdk Version> -syslibroot <sdk> -o <output>` +
     `-dylib -install_name ...` 或 `-e _main` + `<ldflags>` + objects +
     `-lSystem`；显式本地模式仍用 `ld64.lld` 同参数；
   - 签名：`<ldid> -Cadhoc`；有 entitlements 用附着 `-S<plist>`，无则 `-S`；
   - 校验：thin 64-bit LE Mach-O、`cputype=ARM64`、`cpusubtype` 与
     `target_arch` 匹配（arm64e=2）、filetype 匹配
     `MH_EXECUTE`/`MH_DYLIB`；`LC_CODE_SIGNATURE` 唯一且范围合法；
     SuperBlob（`0xfade0cc0`）内 CodeDirectory（`0xfade0c02`）flags 必须含
     `CS_ADHOC (0x2)`；有 entitlements 时必须存在嵌入 entitlements slot
     （`0xfade7171`）且解析后的 plist 与源 plist 一致，无 entitlements 时
     不得多出该 slot；manifest 记录工具/SDK/签名/产物哈希与 Mach-O 身份，
     无时间戳/绝对路径/私有路径。
5. 确定性与验证：workflow 用同一输入构建 run1/run2，分别
   `./tools/build userland --verify <dir>`，`diff -r` 确认字节一致，打印
   `shasum -a 256` 与 `manifest.json`，上传 artifact `userland-examples`
   （`bin/hello-example`、`lib/libexample.dylib`、`manifest.json`）。
   合成样例源码/entitlements/manifest 在 `userland/examples/`（SPDX 完整）。

### 方案 A（显式本地 SDK，仍支持）

本机合法持有 iPhoneOS SDK 时，可将其放在 gitignored
`inputs/userland/iPhoneOS.sdk`（或仓库外），配置
`inputs/userland/toolchain.toml`（`schema_version=1`、`mode="explicit"` 或省略、
`clang`、`ld64_lld`、`ldid`、`sdk_root`）；或使用 CLI/环境变量显式指定。
显式模式使用 pinned LLVM 19.1.0 源码构建的 clang/ld64.lld + pinned ldid；
`tools/build userland --check` 校验 pins/SDK 标记/工具约束，非 macOS 无 SDK 时
明确失败。也可在 macOS 上通过 `mode="xcode"`/`--xcode-sdk` 使用方案 B。

## 4. 局限与未测项

1. **SDK 不落库**：Apple SDK/框架头/库 stub 只在 macOS runner 存在，产物
   manifest 记录 canonical name/version 与工具哈希；runner 升级导致 Xcode/SDK
   版本变化会反映在 manifest/SDK version，完整构建须固定 runner image
   （`pins/tooling.toml [[ci_runner]]`）并核对日志。
2. **本机 Linux**：无 macOS/Xcode，`--xcode-sdk` 明确报错（不伪造/不搜索 PATH）；
   本地真实构建需方案 A 的 gitignored SDK 或使用 CI artifact。
3. **ldid 许可**：`ldid` 为 AGPL-3.0，仅作为构建/签名工具使用，不链接进目标
   二进制、不随仓库分发；macOS 资产在 workflow 中按 pin 校验后临时使用。
4. **运行期未验证**：AMFI/entitlements、arm64e/PAC、dyld 加载与真机执行需
   T-M2-16 真机阶段验证；本任务只验证真实 Mach-O 构建/签名/结构/确定性。
5. **具体组件**：T-M2-02/11/12 的工具/recovery/Safari 源码与产物不在本任务
   范围；它们按本框架与 `userland.yml` 模式构建，不能复制旧仓产物/预编译
   二进制。T-M2-11 与 T-M2-12 已按本框架接入 `userland/targets.toml` 与
   `userland.yml`（`userland-tools` / `userland-safari` artifact）；T-M2-02 recovery 载荷已按同一方案 B workflow 模式接入
   `.github/workflows/recovery.yml`（macOS CI run `52627729806` 成功）。

## 5. T-M2-02 / T-M2-11 / T-M2-12 边界

- 可在主机侧实现：源码/头/entitlements/target manifest、纯逻辑/协议 host
  tests、合成 fixture、静态/参数校验；macOS CI 可构建真实 arm64e Mach-O 样例
  与后续组件，产物只上传为 artifact/写入 gitignored `artifacts/`，不入库。
- 必须继续禁止：伪造 Mach-O/签名；提交 Apple SDK/头/二进制；引入旧仓产物；
  未验证就宣称真机可用；真机替换/运行（T-M2-13/T-M2-16 与用户确认）。
- T-M2-12 交付：`userland/safari/` 清理重写 wrapper/NoJIT/injection 源码与
  `tests/test_userland_safari.py`；`userland/targets.toml` 新增
  `mobilesafari-wrapper`（`sign_identifier = "com.apple.mobilesafari"`）、
  `sweet-nojit`、`sweetinject`；`userland.yml` 构建双跑/verify/diff 并上传
  `userland-safari` artifact；Apple 原版二进制与原始 entitlements 不入库。
  2026-12-30 macOS CI run `52616987733` 成功，artifact `userland-safari` 的
  wrapper/dylib/sweetinject 均 arm64e/PAC00、`-Cadhoc` flags 0x2、双构建一致；
  哈希见 `userland/README.md` 与 `调试记录/2026-12-30-tm2-12-userland-safari/`。
