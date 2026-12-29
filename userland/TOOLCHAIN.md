# Userland 工具链 pin、来源核验与阻塞报告（T-M2-10）

> 日期：2026-12-29
> 结论：**BLOCKED — 缺合规可用的 Apple iPhoneOS SDK / libSystem / framework
> stubs**。开源编译器/链接器/签名器与 pin/构建框架已就绪并可用 fake/mock 工具链
> 测试验证；真实 arm64e/iOS 用户态可执行文件/dylib 的链接与签名构建尚未通过，
> 在用户提供本地私有 SDK 或批准替代路径前不宣称构建成功。

## 1. 需求与目标 ABI

- 目标：iOS 18.7.8、arm64e、Darwin 64-bit little-endian Mach-O 用户态可执行
  文件（`MH_EXECUTE`）与 dylib（`MH_DYLIB`），`ldid -Cadhoc` 签名 + 可选
  entitlements；对应 T-M2-02（recovery 载荷）、T-M2-11（基础工具）、
  T-M2-12（Safari/WebContent 修复）。
- ADR-0009 说明首阶段恢复载荷不要求 arm64e/PAC，T-M2-10/T-M2-16 再复核；
  当前 pin 仍按任务目标固定为 `arm64e-apple-ios18.0`，框架支持 pins 中
  `arm64`/`arm64e` 与目标 triple 一致校验（单一事实来源在
  `pins/tooling.toml [userland_toolchain]`）。
- 约束：不提交 Apple 私有 SDK/头文件/二进制；不使用来源不明预编译产物；不从
  旧开发仓/归档仓复制代码或产物；主机不接触设备。

## 2. 已固定并核验的来源（2026-12-29）

| 组件 | 来源 pin | 核验结果 | 许可 |
| --- | --- | --- | --- |
| 编译器 `clang` + 链接器 `ld64.lld` | `pins/gpu-userland.toml [llvm]`：LLVM 19.1.0，tag `llvmorg-19.1.0`，commit `a4bf6cd7cfb1a1421ba92bca9d017b49936c55e4` | `git ls-remote` 确认 annotated tag `4adc0e42…` → commit；GitHub release 资产实际下载并 `sha256sum`/size 核验：`llvm-19.1.0.src.tar.xz` 67,815,252 B / `a8b141cb…`、`clang-19.1.0.src.tar.xz` 23,507,412 B / `03c3be44…`、`lld-19.1.0.src.tar.xz` 1,645,272 B / `8d125e75…`；`LICENSE.TXT` raw HTTP 200 | Apache-2.0 WITH LLVM-exception |
| 签名器 `ldid` | `pins/tooling.toml [ldid]`：`ProcursusTeam/ldid v2.1.5-procursus8`，commit `18255c55405ab1702d8677bf42018eadc76e0b87`，Linux x86_64 资产 3,785,216 B SHA-256 `d7d8c8b0…` | `git ls-remote` tag 指向该 commit；本机 `~/.local/bin/ldid` SHA-256 与 pin 一致；`COPYING` 为 AGPL-3.0；实测 minimal arm64e Mach-O 可签署并写入 flags=0x2(adhoc) 与 `LC_CODE_SIGNATURE` | AGPL-3.0 |
| recovery sshd 来源 | `pins/tooling.toml [dropbear]`（T-M2-01 已 pin Dropbear 2024.86） | 已有核验记录；需在 SDK 就绪后按框架构建 | MIT-style + public domain 等 |

核验命令摘要（有代理环境）：

```sh
git ls-remote https://github.com/llvm/llvm-project \
  refs/tags/llvmorg-19.1.0 refs/tags/llvmorg-19.1.0^{}
curl -L -o llvm-19.1.0.src.tar.xz \
  https://github.com/llvm/llvm-project/releases/download/llvmorg-19.1.0/llvm-19.1.0.src.tar.xz
# 对 llvm/clang/lld 三个 release tarball 执行 sha256sum 与 stat -c %s
sha256sum "$(command -v ldid)"   # 与 pins/tooling.toml [ldid].sha256 一致
```

本机工具探测（Ubuntu 24.04 x86_64，clang 18.1.3 + `/usr/lib/llvm-18/bin/ld64.lld`
+ pinned ldid）：

- `clang --target=arm64e-apple-ios18.0 -c` 可在**无任何 SDK 头文件**时编译纯
  freestanding 源并产出 arm64e Mach-O object；
- `ld64.lld -arch arm64e -platform_version ios 18.0 18.0 -e _main` 可在不链接
  `libSystem` 时产出最小 thin arm64e `MH_EXECUTE`；
- `ldid -Cadhoc -Sents.plist <macho>`（`-S` 必须附着路径）成功签名，`ldid -h`
  显示 `flags=0x2(adhoc)`、`LC_CODE_SIGNATURE` 位于文件尾；但仅签不链接标准库
  的玩具二进制，不等价于可运行 iOS 用户态工具；
- 缺 SDK 时任何包含 `<stdio.h>`、`<stdlib.h>`、`<objc/...>`、`libSystem` 或
  Foundation/CoreFoundation 调用的真实工具都无法编译/链接。

## 3. 已评估的开源替代与为何不足

| 候选 | 核验 | 是否能满足 iOS 用户态构建 | 结论 |
| --- | --- | --- | --- |
| LLVM clang + `ld64.lld` + llvm-ar/otool（LLVM 19.1.0） | 见上表，已 pin | 仅提供编译器/链接器/目标文件工具；无 iPhoneOS 头文件、`libSystem.tbd`、框架 stub 与运行库 | **采用为编译器/链接器** |
| Apple OSS `apple-oss-distributions/Libc` | 仓库存在；`git ls-remote` 可读 tag/commit；`APPLE_LICENSE` / `LICENSE` 核验为 APSL-2.0；提供 Libc 源与部分 `include/` | 不提供完整 iPhoneOS SDK 布局、`libSystem.tbd`、框架头（Foundation/UIKit/IOKit 等）、dyld shared cache/库 stub，也不含 Xcode 工具链与私有头；在 Linux 上自行拼装完整 iOS libSystem/SDK 属大型独立工程且无法保证 ABI 完整 | 不足以解阻；不引入为构建输入 |
| Apple OSS `dyld`、`cctools`、`ld64` | 仓库存在；`APPLE_LICENSE` HTTP 200 为 APSL-2.0；cctools/ld64 功能已被 LLVM `ld64.lld` 覆盖 | 同样只是单个组件源码，不是 SDK；交叉构建 Darwin cctools/ld64 还需 Apple 头/工具链，且不解决头文件/库 stub 缺失 | 不采用（避免重复链接器与额外构建链） |
| Darling（`darlinghq/darling`） | `git ls-remote` HEAD `b6549fd6…`；`LICENSE` HTTP 200 为 GPL-3.0；README 目标是 Linux 上运行 macOS 软件 | 面向 macOS x86_64/arm64 兼容层，不是 iOS 18 arm64e SDK；无法提供 iPhoneOS SDK 头/stub，许可证与目标 ABI 均不匹配 | 不采用 |
| 旧仓/第三方预编译二进制或公开重分发的 Apple SDK | 禁止：来源不明/Apple 私有文件不可入库不可分发 | 违反仓库红线（不得提交 Apple 私有 SDK/头文件/二进制；无溯源预编译产物不入发布） | 禁止 |

## 4. 阻塞事实与缺失清单

框架与 pin 能验证并拦截以下缺失，但无法自行补出：

1. **iPhoneOS SDK**：`iPhoneOS.sdk`（与 iOS 18.7.8/arm64e 匹配或兼容）包含
   `SDKSettings.json`、`usr/include`（标准 C/POSIX/Objective-C 头）及
   `usr/lib/libSystem.tbd`；需用户合法持有并仅放本机 gitignored 输入。
2. **框架与库 stub**：`System/Library/Frameworks/{Foundation,CoreFoundation,
   UIKit,...}.framework` 头文件及 `.tbd`/stub 库，供 T-M2-11/T-M2-12 所需
   Apple API 链接。
3. **iOS 运行时验证**：即使链接通过，AMFI/entitlements、arm64e/PAC、dyld
   加载与真机执行仍只能在 T-M2-16 真机阶段验证；本任务不接触设备。
4. **Dropbear Darwin/iOS 适配**：`pins/tooling.toml [dropbear]` 已固定 2024.86
   源码，但在无 SDK 时不能编译/链接出 Darwin Mach-O `sshd`（T-M2-02 执行前需
   先解决本阻塞或按主控指示处理）。

## 5. 需要用户提供/决策的输入

**方案 A（推荐，最小改动）**：用户提供本地 iPhoneOS SDK（Xcode 内
`iPhoneOS*.sdk` 或合法来源的 SDK 目录），放入 gitignored
`inputs/userland/iPhoneOS.sdk`（或仓库外路径），并在
`inputs/userland/toolchain.toml` 指向 clang / ld64.lld / ldid / sdk_root；
随后 `tools/build userland --check` 应通过，T-M2-11/T-M2-12/T-M2-02 可运行真实
构建与签名校验。SDK 与私有头不入库、不分发。

**方案 B（macOS CI 路径）**：若用户批准在 macOS runner（`macos-15-intel`，
Xcode 已装）使用其 iPhoneOS SDK 构建用户态，需要新任务/决策固定 runner 与
Xcode/SDK 版本、产出签名 Mach-O 的 CI artifact 与 manifest；本任务未启用该
路径（不修改 kernel workflow，不在无确认下依赖 runner SDK 许可）。

**方案 C（保持阻塞）**：在 SDK 到位前，T-M2-02/T-M2-11/T-M2-12 只做纯逻辑/
契约/配置/manifest/host 测试；含 Mach-O 产物的构建必须经本框架显式失败，不得
伪造二进制或宣称可启动。

## 6. T-M2-02 / T-M2-11 / T-M2-12 可执行边界（当前）

- 可继续：编写源码/头/entitlements/target manifest、纯逻辑与协议编码、host
  测试用合成输入、针对已 pin 工具链的静态/参数校验、文档/证据；使用
  `userland/build_framework.py` 的 fake 工具链 fixture 做构建流程回归。
- 不可做/必须失败：真实 `tools/build userland` 构建（缺 SDK 必非零失败且无
  产物）；伪造 Mach-O/签名；提交 Apple SDK/头/二进制；引入旧仓产物；在真机
  替换/运行（另需 T-M2-13/T-M2-16 与用户确认）。
- 解阻后：T-M2-02 用本框架产出 recovery 二进制与确定性 USTAR/manifest；
  T-M2-11/T-M2-12 产出工具/dylib/注入产物并记录 manifest 哈希，供 runtime
  overlay 引用。
