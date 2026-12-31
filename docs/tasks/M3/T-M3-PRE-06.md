# T-M3-PRE-06 — iOS 18.7.8 驱动/编译插件 C ABI 头与 Metal .bundle 确定性打包契约（主机侧）

- **状态**：done
- **依赖**：无（前置输入已在 `main`：`T-M3-PRE-02` 验收产物 `docs/gpu-metal-ios18-spi-forensics.md` 与 `tests/gpu_ios18_spi_contract.json` 已提供经主控原始镜像复核的 `confirmed-static` 契约与 `open-item` 清单；本卡纯主机源码与打包契约，不接触真机、不安装 rootfs）
- **证据**：提交 `473bad81c8068aa5c810e081f5c9c7322ad2968b` 经主控 `--no-ff` 合并入 `main`；恰好新增 4 个白名单文件（`userland/gpu/include/mtl_plugin_contract.h`、`userland/gpu/pack_bundle.py`、`userland/gpu/README.md`、`tests/test_userland_gpu_bundle.py`），既有文件零修改。主控代码审查确认：C 头仅含 `<stddef.h>/<stdint.h>`、路径前缀/后缀/`..` 检查无越界读、4 个已证 typedef 精确（`ReleaseReply` 1 参、`BuildRequestWithSerializedBitcode` 13 参无 `x8` sret）、`BuildRequest`/`WithOptions` 仅符号名宏、`targetData` 未定义结构体；`pack_bundle.py` 用 staging 临时目录原子替换、外部 manifest 校验 size/sha256 且拒绝 `Info.plist` 含 IOKit 属性键。主控在 worktree 与合并后 `main` 重跑 27 个单测（C 正向 `_Generic`/类型断言编译通过、3 个 C 负例编译均拒绝、17 个打包/plist/manifest 负例全部非零退出）与 `./tools/check` 全绿（合并后 887 tests across 69 modules），`tools/tasks validate --check-board` 与 `tools/evidence --check` 通过。证据归档 `调试记录/2026-12-31-b1-gpu-plugin-bundle-contract/`。
- **未测/遗留**：未编译/签名 iOS Mach-O 二进制、未用 `ldid` 签名、未安装进 `runtime/overlay.toml`、未真机验证加载与 AMFI/entitlements；`targetData` 布局、`BuildRequest`/`WithOptions` 精确类型、`BuildRequestWithSerializedBitcode` 运行时语义、`serviceFlags`/`chipID` 常量与真机 `IOAcceleratorES` 属性均保留 open-item（后续真机最小探针解锁，需 M1/M2 通道与授权）。
- **目标**：把 `T-M3-PRE-02` 已证实的 iOS 18.7.8 Metal 驱动加载与编译插件 ABI 边界固化为 B1 自研用户态栈可直接 `#include` 的**薄 C 契约头**和**确定性 `.bundle` 组装/校验工具**，让后续 macOS/iOS CI 驱动与编译插件任务从同一份事实来源构建，而不是各自抄 macOS/Metal 4 头或写错属性来源。
- **一句话边界**：只做 C 头契约 + Python 标准库打包/校验脚本与主机测试；**不编译 iOS Mach-O 二进制、不签名、不安装进 overlay/rootfs、不进 `daily`**，未证实的 ABI 结构不编造成 C struct。

## 已证实输入事实（来自 `docs/gpu-metal-ios18-spi-forensics.md`，执行时以该文与 `tests/gpu_ios18_spi_contract.json` 为准并核对）

1. **驱动插件加载链（`confirmed-static`）**：
   - Metal 匹配 IOKit 服务名 **`IOAcceleratorES`**（`IOServiceMatching("IOAcceleratorES")`）；
   - 从 **IOKit service registry 属性**（`IORegistryEntryCreateCFProperty`）读取 **`MetalPluginName`**（必需 CFString）与 **`MetalPluginClassName`**（可选 CFString）——**这两个是 IOKit registry 属性键，不是 Metal 直接读的 Info.plist 键**；
   - bundle 路径 = `/System/Library/Extensions/` + `<MetalPluginName>` + `.bundle`；类解析：若 `MetalPluginClassName` 存在且为 CFString 则 `[bundle classNamed:<MetalPluginClassName>]`，否则/失败回退 `[bundle principalClass]`（`NSPrincipalClass` 仅经此 NSBundle 回退间接受益，Metal 代码不直接读 `NSPrincipalClass`）；候选类必须 `isSubclassOfClass:_MTLDevice`；
   - 插件设备实例化调用**单参 `initWithAcceleratorPort:`**（ObjC 方法签名 `(id, SEL, io_service_t)`，参数 `port` 在 `x2`），返回后 `_MTLAddDevice` 注册；继承链 `_MTLDevice` ← `MTLIOAccelDevice` / `IOGPUMetalDevice`（两者均直接继承 `_MTLDevice`），`IOGPUMetalDevice` 单参转发 `initWithAcceleratorPort:options:`（`options=0`）；
   - 推荐基类：最小 `_MTLDevice` 子类并实现 `initWithAcceleratorPort:`（若要兼容 IOGPU `+[IOGPUMetalDevice registerService:]` 路径可选 `IOGPUMetalDevice`，该调用者仍 open-item）。iOS 18.7.8 **无公共 Metal 4**（8 个 `MTL4*` 公共名全 0），**禁止**在头文件引入任何 `MTL4`/`MetalSPI.h`（macOS 27.3）类型或 `IOGPU.tbd`。
2. **编译插件契约（`confirmed-static` 与 open-item 区分）**：
   - 编译插件由 `MTLCompilerPluginInterface::init` 加载：先校验 `pluginPath` 前缀在 **`/System/Library/Extensions/`** 或 **`/System/Library/PrivateFrameworks/`** 内（特殊名 `simulatorDummyPlugin` 例外分支，属内部符号，本契约聚焦标准路径）、后缀为 **`.framework`** 或 **`.bundle`**，然后 `dlopen(path, 5)`（`5 = RTLD_LAZY|RTLD_LOCAL`）并 `dlsym` 入口符号（顺序：`MTLCompilerCreate`、`MTLCompilerDelete`、`MTLCompilerBuildRequestWithOptions`（失败回退 `MTLCompilerBuildRequest`）、`MTLCompilerBuildRequestWithSerializedBitcode`、`MTLCompilerReleaseReply`）；
   - 导出的 C 符号名（注意无下划线 C 源名 / Mach-O 符号名带前导 `_`）：`MTLCompilerCreate`、`MTLCompilerDelete`、`MTLCompilerBuildRequest`、`MTLCompilerBuildRequestWithOptions`、`MTLCompilerBuildRequestWithSerializedBitcode`、`MTLCompilerReleaseReply`；
   - `confirmed-static` 的精确 C 签名/槽位：
     - `MTLCompilerCreate`：`void *(*)(const void *targetData, size_t size)`（`x0=targetData, x1=size`，返回 `x0` 指针，无 `x8` sret）；**但 `targetData` 内部布局未证实（open-item）**：iOS AGX 实现按 12 字节头 + 两段变长 payload 读取（`ldp w19,w22,[x0]`、`ldr w23,[x0,#8]`、`add x24,x0,#0xc`、`0xc+w22+w23`），与 TurnipMetal `size==4` 4 字节 chipID 不同——**所以头文件里严禁定义 `targetData` 的 C struct 字段布局或 `chipID` 偏移常量**，只传 `const void *`/`size_t` 并在注释标 open-item；
     - `MTLCompilerDelete`：`void (*)(void *plugin)`（仅 `x0`）；
     - `MTLCompilerReleaseReply`：`void (*)(void *plugin)`（**仅 1 参 `x0`，不读 `x1`**）；
     - `MTLCompilerBuildRequestWithSerializedBitcode`：`int (*)(void *plugin, const void *keyBytes, size_t keySize, uint32_t flags_or_ver, const void *bitcode, size_t bitcodeSize, const void **out0, size_t *out1, const void **out2, size_t *out3, const void **out4, size_t *out5, const char **error)`——共 **13 个参数槽位**（`x0..x7` 8 个 + 栈 5 个；`arg7..arg12` 即 `x6,x7` + 4 个栈槽为 6 个输出指针，`arg13` 为 `const char** error`），返回 `int w0`，**无 `x8` sret**。槽位数/宽度与 TurnipMetal `compiler/plugin.cpp:33-34` 对应，但 AGX 该入口实现当前静态观测为清零 6 输出、写 `*arg13` 错误并返回 `1`（是否系统运行时主用路径标 `open-item`）；形参名用中性名（如 `arg4_u32` 或 `flags_or_version` 并注释语义 open-item），不臆造第 4 参一定是 `flags`；
     - **`MTLCompilerBuildRequest` 与 `MTLCompilerBuildRequestWithOptions` 的精确类型语义仍为 `open-item`**（只确认返回 `int`、无 `x8` sret、一定输入槽大致范围）——因此**头文件里不给它们写看似精确的强类型函数指针 typedef**（避免下游错误解引用结构体），只提供它们的符号名字符串宏，并用注释明确列出已知事实与 open-item 解锁条件。
   - `serviceFlags`/`openGLServiceFlags` 位含义与 `a640 chipID` 未证实（open-item），**头文件严禁定义这些常量值**。

## 范围（只允许新建以下文件；既有文件零修改）

1. 新建 `userland/gpu/include/mtl_plugin_contract.h`（纯 C11 freestanding 可编译，只 include `<stdint.h>` 与 `<stddef.h>`，带 include guard 与 `extern "C"` 保护，首行 `/* SPDX-License-Identifier: BSD-2-Clause-Patent */`——本头为本仓自研契约声明，不含 Apple 私有头文本复制）：
   - 编译插件导出名宏：`MTL_COMPILER_ENTRY_CREATE "MTLCompilerCreate"` 等 6 个符号名宏；建议同时提供带前导下划线的 Mach-O 符号名宏或注释说明（二选一统一，测试验证与 `T-M3-PRE-02` JSON 中导出名去下划线一致）；
   - `dlopen` flags 宏 `MTL_COMPILER_PLUGIN_DLOPEN_MODE 5`（注释标 `RTLD_LAZY|RTLD_LOCAL` 值来自 `MTLCompilerService` 静态证据）、允许路径前缀数组/宏（两个）与后缀数组/宏（两个）；
   - `confirmed-static` 4 个入口的精确 C typedef（命名如 `mtl_compiler_create_fn`、`mtl_compiler_delete_fn`、`mtl_compiler_build_serialized_fn`、`mtl_compiler_release_reply_fn`），**不给 `BuildRequest`/`BuildRequestWithOptions` 强类型调用 typedef**（仅符号名宏）；提供纯 C 内联路径校验函数或静态声明（若写 `static inline int mtl_compiler_plugin_path_allowed(const char *path)` 纯 C 实现：只比较前缀与后缀、拒绝空路径/含 `..` 路径分量的路径，不调用 `strstr`/`strcmp` 等 libc 函数，自己写字符循环比较！这样该头甚至能 `-ffreestanding` 编进无 libc 环境，测试也好写）；
   - Metal 驱动加载侧常量宏：IOKit 服务名 `"IOAcceleratorES"`、IOKit 属性键 `"MetalPluginName"` 与 `"MetalPluginClassName"`、bundle 安装目录前缀 `"/System/Library/Extensions/"` 与后缀 `".bundle"`、selector 名 `"initWithAcceleratorPort:"` 与 `"initWithAcceleratorPort:options:"`；基类/契约只用注释与宏常量表达（不在纯 C 头里 `#include <objc/...>` 或声明 Apple 私有类，保持 C 可编译）；定义 `MTL_PLUGIN_DEVICE_INIT_SELECTOR` 为 `"initWithAcceleratorPort:"`；
   - **负向红线测试锚点**：头中不得出现 `MTL4`、`MTLCompilerBuildRequestWithOptions` 的强类型 `typedef` 函数指针（只允许字符串宏）、不得出现 `serviceFlags` 数值定义（如 `#define ...SERVICE_FLAGS 0x`）、不得定义 `targetData` struct 字段（如 `chip_id`/`chipID` 结构字段）。
2. 新建 `userland/gpu/pack_bundle.py`（可执行 Python 3 stdlib CLI，`#!/usr/bin/env python3` + SPDX 头，`argparse` 子命令 `build` 与 `verify`，纯 `plistlib`/`hashlib`/`json`/`pathlib` 实现，**不依赖 Apple 工具、不签名、不调用外部编译器**）：
   - `build --bundle-name <name> --executable <path> --output-dir <dir> [--principal-class <ObjC类名>]`：
     - `--bundle-name` 是将来写进 IOKit `MetalPluginName` 属性的名字：严格匹配 `^[A-Za-z0-9][A-Za-z0-9._-]*$` 且长度 1..64、拒绝 `..`、路径分隔符与空串；
     - 产出的 bundle 目录为 `<output-dir>/<bundle-name>.bundle/`，内含：
       - `Info.plist`（`plistlib` `FMT_XML` `sort_keys=True` 确定性写入）：包含通用 CFBundle 键 `CFBundleName`（= `<bundle-name>`）、`CFBundleIdentifier`（显式参数或确定性默认如 `"org.raphael.gpu." + 小写 bundle 名`——**不要硬编码 Apple bundle id**）、`CFBundleExecutable`（= 可执行文件名）、`CFBundlePackageType` = `"BNDL"`、`CFBundleVersion` 与 `CFBundleShortVersionString`（固定默认 `"1.0"` 或显式参数，不用当前时间）；当且仅当显式给了 `--principal-class` 时写 `NSPrincipalClass`（校验 ObjC 类名匹配 `^[A-Za-z_][A-Za-z0-9_]*$`，并说明它走 `principalClass` 回退路径），未给 `--principal-class` 时**不写 `NSPrincipalClass`**（对应由 IOKit `MetalPluginClassName` 指定类名的路径）；
       - 可执行文件（复制 `--executable` 到 `<bundle>/<CFBundleExecutable>`；`CFBundleExecutable` 默认取输入文件名，若文件名非纯 `[A-Za-z0-9._-]` 则拒绝并提示显式改名）；
       - bundle 内 `bundle-manifest.json`（或放 `<output-dir>/<bundle-name>.bundle.manifest.json` 放在 bundle 目录外——**建议 manifest 放 `<output-dir>/<bundle-name>.bundle.manifest.json` 放在 bundle 目录外**，使 bundle 目录内只含运行时需要的 `Info.plist` 与可执行文件，不往运行时 bundle 塞多余文件）：记录 `bundle_name`、相对文件列表（每个文件 `path`（相对 bundle 根）、`size`、`sha256`）、`info_plist_sha256`、契约版本常量，无墙钟时间戳、无绝对路径。
     - 同一输入运行两次到不同目录，bundle 内所有文件与外部 manifest 文件**逐字节一致**（`Info.plist` 用固定 `plistlib` 参数，manifest `json.dumps(..., indent=2, sort_keys=True)` + 固定换行）。
   - `verify --bundle <path 到 .bundle 目录>`：
     - 校验目录后缀是 `.bundle`、恰好只含 `Info.plist` 与 `CFBundleExecutable` 两个文件（不允许额外未声明文件/子目录/符号链接逃逸），`Info.plist` 能被 `plistlib` 解析且必需键类型正确（`CFBundlePackageType == "BNDL"`、`CFBundleExecutable` 匹配文件名）、`CFBundleExecutable` 文件存在非空；
     - **拒绝在 `Info.plist` 中出现 `MetalPluginName` 或 `MetalPluginClassName` 键**（因为它们是 IOKit registry 属性键，写进 plist 说明作者混淆了属性来源，明确报错）；
     - 校验 `NSPrincipalClass`（若存在）是合法 ObjC 类名字符串；
     - 若同目录旁存在对应 `<name>.bundle.manifest.json` 则逐项核对 size/sha256；`verify` 也支持显式 `--manifest <path>` 强制要求并核对 manifest（任一文件字节被篡改或增删文件时返回非零退出码并打印明确 `FAIL ...`）。
3. 新建 `tests/test_userland_gpu_bundle.py`（纯 Python stdlib unittest，在 `tempfile.TemporaryDirectory` 里造非 Apple 的假输入二进制字节（如 `b"\x7fELFfake-host-fixture"` 或最小合成字节即可，打包工具按字节处理不依赖文件格式）测试；不读 `artifacts/`、不需要私有 SDK/镜像、不联网）：
   - **C 头正向编译与强类型 ABI 校验**：用宿主 `cc`（优先 `cc`，回退 `clang`/`gcc`）以 `-std=c11 -ffreestanding -Wall -Wextra -Werror -fno-builtin` 编译一段测试 C 源，里面把本仓 4 个 typedef 赋给测试桩函数并用 `_Static_assert` 或 `_Generic` 做**精确函数指针类型兼容检查**（如 `typedef` 类型与预期签名一致编译 rc=0；确认 `mtl_compiler_release_reply_fn` 是单参、`mtl_compiler_build_serialized_fn` 是 13 参且第 4 参是 `uint32_t` 兼容宽度、返回 `int`）；
   - **C 头负向编译测试（证明类型写错会被编译器拒绝）**：在临时目录写 3 个负例 C 文件分别尝试：(a) 把 2 个参数的函数指针赋给 `mtl_compiler_release_reply_fn`（双参错误签名）；(b) 把 12 参函数赋给 `mtl_compiler_build_serialized_fn`（少一参错误签名）；(c) 调用未定义的 `BuildRequestWithOptions` 强类型 typedef 名（或检查 `chipID` 成员不存在于头中）——用 `-Werror=incompatible-pointer-types` 编译断言**每个负例 rc != 0**（正向对照 rc == 0）；
   - **头静态边界断言**：读 `mtl_plugin_contract.h` 文本确认含 6 个入口名、`IOAcceleratorES`、`MetalPluginName`、`MetalPluginClassName`、`initWithAcceleratorPort:`，且不含 `MTL4`、不含 `chip_id`/`chipID` 成员定义、不为 `BuildRequest`/`BuildRequestWithOptions` 提供强类型调用 typedef、不定义 `serviceFlags` 数值；
   - **打包/校验功能与 ≥8 个失败负例**：覆盖确定性（两次 build 目录树与外部 manifest 全部字节一致）、路径布局（`<name>.bundle/Info.plist` + 可执行文件、外部 manifest 在 `.bundle` 外）、未给 `principal_class` 时 plist 无 `NSPrincipalClass`、给时 plist 有 `NSPrincipalClass`；负例至少覆盖：非法 `bundle-name`（含 `/` 或 `..`）拒绝、非法 ObjC 类名拒绝、`Info.plist` 被塞入 `MetalPluginName` 键时 `verify` 拒绝、塞入 `MetalPluginClassName` 键拒绝、可执行文件内容被篡改后带 manifest `verify` 返回非零、删除可执行文件拒绝、bundle 目录多出未声明文件拒绝、`CFBundlePackageType` 改成非 `"BNDL"` 拒绝。

## 非目标 / 红线

- **既有文件零修改**：不改 `userland/build_framework.py`、`userland/targets.toml`、`userland/README.md`、`runtime/overlay.toml`、`tools/`、其它 `tests/` 文件、任何任务卡/`TASKS.md`/`STATUS.md`/`SUBSYSTEMS.md`、`tests/test_tasks_board.py`、文档 `docs/`（不新建 `docs/` 报告文件，设计说明写进 `userland/gpu/README.md` 新文件！）。状态由主控维护。
  → 因此白名单允许的第 4 个新文件是 **`userland/gpu/README.md`**（说明契约来源 `T-M3-PRE-02`、哪些已 `confirmed-static`、哪些 open-item 未写进头、如何 build/verify `.bundle`、后续真机探针与 macOS CI 编译任务的边界）。除此之外只允许上面列的 `userland/gpu/include/mtl_plugin_contract.h`、`userland/gpu/pack_bundle.py`、`tests/test_userland_gpu_bundle.py` 共 **4 个新文件**。
- 不接触手机、不调用 `tools/device`、不运行 `fastboot`/`adb`；不读取或打包 Apple 私有 framework/dylib 二进制；测试只用临时合成字节；不把打包工具输出写进仓库（全部在 `tempfile` 下产生）；不引入 macOS `IOGPU.tbd` 或 Metal 4 SPI。
- 不签名（不在本卡调用 `ldid` 改二进制；如需说明签名在后续 overlay 任务做）；产物不入库；不 push（本卡无 push 授权，只做本地提交）。
- git 文件文本不含 `/home/`、`/Users/`、废弃旧仓全名（`UniXNU-raphael-iOS18-K20Pro`、`UniXNU-raphael-next`）、sudo 口令、私钥、序列号/MAC；`.py`/`.h` 首行带合适 SPDX（本仓自研 `BSD-2-Clause-Patent`）。新文件先 `git add` 再跑 `./tools/check`。

## 验收

- [x] `git diff --name-only main...HEAD` **恰好只有 4 个新文件**（`A` 状态，零 `M`）：`userland/gpu/README.md`、`userland/gpu/include/mtl_plugin_contract.h`、`userland/gpu/pack_bundle.py`、`tests/test_userland_gpu_bundle.py`；`git status --porcelain` 干净。
- [x] `python3 -m unittest -v tests.test_userland_gpu_bundle` 全过（正向 C 编译与 `_Generic`/类型兼容断言通过、3 类负例 C 编译均非零拒绝、双构建确定性一致、≥8 个打包/manifest/plist 负例全部按预期非零拒绝）。
- [x] 新文件 `git add` 后 `./tools/check` 全绿；`python3 tools/tasks validate --check-board` 通过（未改卡状态，75→79 卡看板在基线已同步）；`python3 tools/evidence --check` 通过。
- [x] 证据归档工作区 `调试记录/2026-12-31-b1-gpu-plugin-bundle-contract/`（`README.md`、`结论.md`、脱敏 `commands.txt`、`logs/` 保存 unittest 与 C 编译/负例测试输出；若写 `evidence.json`，`date`=`"2026-12-31"`、`topic`=`"b1-gpu-plugin-bundle-contract"`，并用主仓 `tools/evidence --check --evidence-dir /home/zengfan/文档/默认项目/k20pro/调试记录` 验证 OK 且无新增 warning——该绝对路径只在 shell 用，不进 git 文件）。

## 工作目录与报告纪律

- 只在主控创建的 worktree `/home/zengfan/文档/默认项目/k20pro/worktrees/T-M3-PRE-06`（分支 `feat/T-M3-PRE-06`）操作，每次 `shell` 显式传 `workdir`，`read/edit/write` 用该 worktree 下绝对路径。不要碰主仓 checkout 或其它并行 worktree（`T-M3-PRE-05`/`T-M1-PRE-02` 正在并行）。
- 完成后本地提交（提交说明 `gpu: add userland plugin ABI header and bundle pack contract` 或类似，`area: summary` ≤80 字符，正文写动机/来源/验证/未测项），不 push、不合并 `main`。
- 返回固定报告：`任务 / 结果 / 提交 commit sha / 验证（命令与结果，含 C 负例与 ≥8 负例数） / 证据与产物路径 / 未测与遗留`。
