# userland 构建框架（T-M2-10）

本目录存放 iOS 18 / arm64e 用户态原生组件（HAL、插件、工具、dylib）的源码与
统一宿主构建框架。**当前阶段只落地工具链 pin、构建框架、签名校验与主机测试**；
具体工具源码、Safari/WebContent 修复与 recovery 载荷分别由 T-M2-11、T-M2-12、
T-M2-02 实现。

## 当前状态（阻塞）

- 工具链 pin 已固定（`pins/tooling.toml [userland_toolchain]`）：
  - 编译器/链接器：LLVM `19.1.0`（`clang` + `ld64.lld`，`pins/gpu-userland.toml [llvm]`）；
  - 签名器：ProcursusTeam `ldid v2.1.5-procursus8`（`pins/tooling.toml [ldid]`）；
  - 目标：`arm64e-apple-ios18.0`，固定 `ldid -Cadhoc` 签名（可选 plist entitlements）。
- **阻塞项**：当前没有合规公开来源的 Apple iPhoneOS SDK（头文件、
  `libSystem.tbd`、框架 stub 与运行库），也不再入库/分发 Apple 私有 SDK。
  因此使用真实工具链的 Mach-O 构建**未通过**，`tools/build userland --check`
  在本机会明确失败并列出缺失项，不会伪造产物。完整调查、候选核验与所需用户
  决策见 [`TOOLCHAIN.md`](TOOLCHAIN.md)。

## 入口

```sh
tools/build userland --check
tools/build userland --manifest userland/targets.toml --output artifacts/userland/0.1.0
python3 userland/build_framework.py build --root . --manifest <manifest.toml> \
  --toolchain-config inputs/userland/toolchain.toml
```

- 默认输出目录：gitignored `artifacts/userland/<version>/`；显式 `--output`
  若在仓库内必须位于 `artifacts/` 下（仓库外路径也允许），否则拒绝。
- 默认目标清单：`userland/targets.toml`（T-M2-11/T-M2-12 按实际组件添加；
  本任务不预填假目标）。
- 默认本机配置：`inputs/userland/toolchain.toml`（gitignored）；也可用
  `--toolchain-config`、CLI 参数或环境变量显式指定。仓库内工具/SDK/配置文件
  只允许位于 gitignored `inputs/` 下，否则拒绝（防止把未固定二进制或私有 SDK
  误入库）。

### 工具链配置（本机 gitignored，不入库）

```toml
# inputs/userland/toolchain.toml（示例；路径可为绝对路径或相对仓库根）
schema_version = 1
clang = "/path/to/clang"
ld64_lld = "/path/to/ld64.lld"
ldid = "/path/to/ldid"
sdk_root = "inputs/userland/iPhoneOS.sdk"
```

- 优先级：CLI 参数 > 环境变量 > 配置文件：
  - `RAPHAEL_USERLAND_TOOLCHAIN_CONFIG`（配置文件路径）
  - `RAPHAEL_USERLAND_CLANG`、`RAPHAEL_USERLAND_LD64_LLD`、
    `RAPHAEL_USERLAND_LDID`、`RAPHAEL_USERLAND_SDK_ROOT`
- 框架**不搜索 PATH**：所有工具必须是显式配置的可执行文件路径；子进程使用
  固定环境（`LC_ALL=C`、`TZ=UTC`、`SOURCE_DATE_EPOCH=0`、`ZERO_AR_DATE=1`）且
  不使用 shell。
- SDK 校验：目录存在，`SDKSettings.json` 为带 `CanonicalName`（`iphoneos...`，
  拒绝 simulator/macOS）和 `Version` 的 JSON，且存在 `usr/include` 与
  `usr/lib/libSystem.tbd`。这些仅是进入真实构建的最低门槛；不会替代 Apple SDK。

## 目标清单 schema（`userland/targets.toml`）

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

1. `clang --target=<pin target_triple> -isysroot <sdk> [-std=c11] -O2 -fPIC
   -fno-ident -ffile-prefix-map=<repo>=. -fdebug-compilation-dir=. <cflags>
   -I<include_dirs> -c <repo-relative-source> -o <obj>`；
2. `ld64.lld -arch <pin arch> -platform_version ios <pin min_os_version>
   <sdk Version> -syslibroot <sdk> -o <output>` + `-dylib -install_name ...`
   或 `-e _main` + `<ldflags>` + objects + `-lSystem`；
3. 校验链接产物为 thin 64-bit LE Mach-O、`cputype = ARM64`、filetype 匹配
   `MH_EXECUTE`/`MH_DYLIB`；
4. **签名**：`ldid -Cadhoc`；有 entitlements 时传 `-S<entitlements-path>`（必须
   附着；`ldid` 将分离的 `-S file` 视为待签名输入），无 entitlements 时传
   `-S` 后跟目标；签名后重新解析 Mach-O，要求存在唯一且范围合法的
   `LC_CODE_SIGNATURE`（数据非空且位于文件内），否则按签名失败处理；
5. 生成确定性 `manifest.json`（无时间戳/绝对路径/私有路径；记录 pin 文件哈希、
   target triple、SDK canonical name/version、工具 SHA-256、每源文件哈希、
   entitlements 哈希、未签名/签名哈希、签名标志与 code-signature 范围）；
6. 全 target 成功后在输出父目录临时目录写完并原子替换目标目录；任何一步失败
   清理临时目录、保留已有完整输出（若存在），不发布半成品。

已发布的 `manifest.json` schema v1 可供 T-M2-13 runtime overlay 与 T-M2-15
release manifest 引用；产物必须在 gitignored `artifacts/` 或仓库外。

## 测试与验证

- `tests/test_userland_toolchain.py`：fake/mock 工具链 fixture（合成 clang /
  ld64.lld / ldid 脚本 + 合成 Mach-O 头/load command + 假 SDK 目录）覆盖：
  pin 完整性/引用/坏 pin、缺配置/缺工具/缺 SDK、配置与路径约束、PATH 投毒不
  被调用、executable/dylib 双次构建字节一致、entitlements/签名步骤与失败注入、
  无签名/坏签名/截断 Mach-O 拒绝、无效 manifest/输入/预编译源拒绝、失败无
  半成品且保留旧输出、`tools/build userland` CLI、文档/阻塞声明与 mutation。
- `./tools/check` 自动运行；测试不依赖真实 SDK、网络、真机或私有输入。

## 后续任务边界（工具链未解阻时）

- **T-M2-02**：可实现 recovery init/配置/脚本源码、公钥输入校验、确定性
  bundle/manifest 的 host 逻辑与合成测试；真实 Darwin Mach-O 可执行文件与
  Dropbear 构建需先按 `TOOLCHAIN.md` 提供本地 SDK 或作出决策，不能伪造二进制。
- **T-M2-11**：可实现基础工具的纯逻辑/协议编码/参数校验与 host 测试、编写
  `userland/targets.toml`/entitlements；真实构建由本框架在 SDK 就绪后产出，当前
  必须显式失败，不复制旧仓产物/预编译二进制。
- **T-M2-12**：可清理重写 wrapper/NoJIT dylib 源码、entitlements 与注入工具
  host 逻辑（合成 Mach-O 注入/签名校验）；真实签名 dylib/注入需本地 SDK，
  不含 Apple 原版二进制，也不在真机替换（归 T-M2-13/T-M2-16）。
