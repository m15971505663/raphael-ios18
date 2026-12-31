# GPU 用户态插件契约与 `.bundle` 打包工具（T-M3-PRE-06）

本目录是 B1 自研 Metal 用户态栈的**主机侧契约层**，只包含两类可独立验证的产物：

1. `include/mtl_plugin_contract.h`：iOS 18.7.8 Metal 驱动插件加载与 MTLCompiler 编译插件的薄 C ABI 头（自研声明，纯 C11 freestanding）。
2. `pack_bundle.py`：确定性 `.bundle` 组装/校验工具（Python 3 stdlib，无 Apple 工具依赖、不签名、不编译）。

**边界**：本卡不编译 iOS Mach-O 二进制、不签名、不安装进 rootfs/overlay、不进入 `daily`，也不接触真机。后续用户态驱动/编译器任务以本目录为同一事实来源，而不是各自抄 macOS/Metal 4 头文件或混淆属性来源。

## 契约来源

所有 `confirmed-static` 事实来自 `T-M3-PRE-02` 的静态取证（只读反汇编 iOS 18.7.8 共享缓存与 `MTLCompilerService`）：

- `docs/gpu-metal-ios18-spi-forensics.md`
- `tests/gpu_ios18_spi_contract.json`

## 已证实并写入 C 头的边界（confirmed-static）

- 编译插件导出 C 符号名 6 个：`MTLCompilerCreate`、`MTLCompilerDelete`、`MTLCompilerBuildRequest`、`MTLCompilerBuildRequestWithOptions`、`MTLCompilerBuildRequestWithSerializedBitcode`、`MTLCompilerReleaseReply`（Mach-O 导出带一个前导下划线）。
- 插件路径白名单：前缀 `/System/Library/Extensions/` 或 `/System/Library/PrivateFrameworks/`，后缀 `.framework` 或 `.bundle`；`dlopen` mode 为 `5`（`RTLD_LAZY | RTLD_LOCAL`）。`simulatorDummyPlugin` 是内部特例，不用于自研插件。
- 4 个入口的精确 C typedef：
  - `mtl_compiler_create_fn`：`void *(*)(const void *, size_t)`；
  - `mtl_compiler_delete_fn`：`void (*)(void *)`；
  - `mtl_compiler_release_reply_fn`：`void (*)(void *)`（**仅 1 参** `x0`，不读 `x1`）；
  - `mtl_compiler_build_serialized_fn`：13 参（`void *plugin, const void *key_bytes, size_t key_size, uint32_t flags_or_version, const void *bitcode, size_t bitcode_size,` 6 个交替的 `const void **`/`size_t *` 输出槽，最后 `const char **error`），返回 `int`，无 `x8` sret。
- Metal 驱动加载侧常量：IOKit 服务 `IOAcceleratorES`；IOKit registry 属性键 `MetalPluginName`（必需 CFString）与 `MetalPluginClassName`（可选 CFString）——**它们不是 Info.plist 键**；bundle 路径 `/System/Library/Extensions/<MetalPluginName>.bundle`；候选类必须为 `_MTLDevice` 子类；实际设备实例化调用单参 selector `initWithAcceleratorPort:`（ObjC 方法签名 `(id, SEL, io_service_t)`，参数 `port` 在 `x2`）；`initWithAcceleratorPort:options:` 仅用于 IOGPU 内部转发（`options = 0`）。

## 有意保留为 open-item、未编码进 C 头的部分

以下内容在静态证据中未证实，本头**不提供**强类型 struct/typedef/数值常量，避免下游误用：

- `targetData` 缓冲区布局：iOS AGX 读取 12 字节头 + 两段变长 payload 的线索与 TurnipMetal 的 `size == 4` chip 数模型不同；头内只传 `(const void *, size_t)`，不定义字段或偏移。
- `MTLCompilerBuildRequest` 与 `MTLCompilerBuildRequestWithOptions` 的精确参数/返回类型：只确认返回 `int`、无 `x8` sret 和符号存在，头内只给符号名宏，**不给函数指针 typedef**。
- `MTLCompilerBuildRequestWithSerializedBitcode` 第 4 参语义（仅确认 uint32 宽度）、6 个输出槽的 AGX 语义；AGX 实测该路径清零 6 输出、写 `*error` 并返回 `1`，运行时是否使用仍待真机探针。
- 编译选项位（例如 TurnipMetal 的 `serviceFlags`/`openGLServiceFlags` 位值）与 chip 数值常量：头文件不定义任何数值宏。
- `MetalPluginName`/`MetalPluginClassName` 在 raphael 真机 `IOAcceleratorES` service 上的实际值、AMFI/签名/entitlement 强制力、`NSPrincipalClass` 运行时语义、缓存中未找到 `IOGPUMetalDevice registerService:` 的调用者。
- Metal 4 代际：iOS 18.7.8 公共缓存中 8 个 Metal 4 公共名字均为 0 命中，B1 面向 Metal 3 代际，头与打包契约不引入任何 Metal 4 类型/头文件。

## `.bundle` 打包与校验

`pack_bundle.py` 产出的运行时 bundle 目录**只含** `Info.plist` 与声明的可执行文件；manifest 放在 **bundle 目录外**：

```sh
python3 userland/gpu/pack_bundle.py build \
  --bundle-name RaphaelMetalPlugin \
  --executable /path/to/RaphaelMetalPlugin \
  --output-dir /tmp/raphael-bundle \
  [--principal-class RaphaelMetalDevice] \
  [--bundle-id org.raphael.gpu.raphaelmetalplugin] \
  [--version 1.0]

python3 userland/gpu/pack_bundle.py verify \
  --bundle /tmp/raphael-bundle/RaphaelMetalPlugin.bundle \
  [--manifest /tmp/raphael-bundle/RaphaelMetalPlugin.bundle.manifest.json] \
  [--no-manifest]
```

- 目录布局：`<output-dir>/<bundle-name>.bundle/Info.plist`、`<output-dir>/<bundle-name>.bundle/<可执行文件名>`，以及 `<output-dir>/<bundle-name>.bundle.manifest.json`。
- `Info.plist` 由 `plistlib` XML + `sort_keys=True` 确定性生成：`CFBundleName`、`CFBundleIdentifier`（默认 `org.raphael.gpu.<lower_name>`，可用 `--bundle-id` 覆盖）、`CFBundleExecutable`、`CFBundlePackageType = BNDL`、`CFBundleVersion`/`CFBundleShortVersionString`（默认 `1.0`，可用 `--version` 覆盖）；仅显式传入 `--principal-class` 时才写 `NSPrincipalClass`（用于 `-[NSBundle principalClass]` 回退路径）。**绝不写 `MetalPluginName`/`MetalPluginClassName`**。
- `manifest` 仅含 schema 常量、`bundle_name`、`info_plist_sha256` 和按路径排序的 `files`（`path`/`size`/`sha256`），不含时间戳与绝对路径；同一输入两次 build 到不同目录逐字节一致。
- `verify` 默认强制查找并校验同名外部 manifest（缺失即失败并打印 `FAIL ...`），也支持 `--manifest` 显式指定；`--no-manifest` 只做结构校验。它会拒绝非 `.bundle` 目录、bundle 内多余文件/子目录/符号链接、空或缺失可执行文件、可执行文件名冲突、`CFBundlePackageType != BNDL`、`CFBundleExecutable` 非法或与文件不一致、`Info.plist` 含 `MetalPluginName`/`MetalPluginClassName`、非法 `NSPrincipalClass`、以及 manifest 大小/SHA-256 不匹配。

## 后续任务分工

- **真机探针任务**：只读 dump `IOAcceleratorES` 属性与现有插件 Info.plist/entitlements；RAM-only 诊断 bundle 在 `initWithAcceleratorPort:` 打点；最小 compiler 诊断插件记录 `MTLCompilerCreate` 的 `(targetData, size)`、`compilerBuildRequest` 实际调用入口与 `ReleaseReply` 的 `x1`、`llvmVersion` 选择分支。解锁后才把相应结构/类型补进契约。
- **macOS CI 编译任务**：基于本头与 `pack_bundle.py` 构建 arm64e 驱动/编译插件 Mach-O，并在后续 overlay 任务用 `ldid -Cadhoc` 签名、安装到 `/System/Library/Extensions/`；本卡不涉及签名或 rootfs 安装。
- **测试**：`python3 -m unittest -v tests.test_userland_gpu_bundle`（主机 `cc` 正向/负向编译校验、头静态边界、打包确定性与失败负例，全部在临时目录中运行）。
