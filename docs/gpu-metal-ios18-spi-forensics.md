# iOS 18.7.8 Metal 驱动加载机制与 MTLCompiler 插件 ABI 受控静态取证（T-M3-PRE-02）

> 日期：2026-12-31  
> 任务：`T-M3-PRE-02`（纯主机只读静态取证；不接触真机、不运行/加载任何 Apple 二进制、不挂载 HFS+ 镜像、不重建 rootfs、不修改 IPSW/镜像）。  
> 输入来源：本仓 gitignored T-M2-18 rootfs 基础镜像 `artifacts/rootfs/0.1.0/rootfs-base-0.1.0.img`（size `503224184832` B；由私有 iOS 18.7.8 IPSW 构建，本文只记录脱敏内部路径与缓存文件 size/sha256）。共享缓存内部目录前缀 `raphael/private/preboot/Cryptexes/OS/System/Library/Caches/com.apple.dyld/`；`MTLCompilerService` 完整路径 `raphael/System/Library/Frameworks/Metal.framework/XPCServices/MTLCompilerService.xpc/MTLCompilerService`。  
> 工具版本：`7z` 23.01 (x64)、`llvm-objdump-18` Ubuntu LLVM 18.1.3、Python 3.12.3、capstone 4.0.2（探索用；最终映射/算术由 Python stdlib 完成）。所有结论证据等级只能是 `confirmed-static` 或 `open-item`；不声称运行时加载或真机验证，不构成 M3 Gate 通过依据。

## 输入缓存文件与核验哈希

`.symbols` 实测 `870563840` B、sha256 `f1077bf5cacd4a5f4c0df055f57853bf1d4e6314c23a49a06cc45aa71f180dd7`；全部 69 个缓存文件提取 size 与 `7z l` 未压缩大小逐一核对一致。关键被引用子缓存（顺带核验，均为提取后实测 sha256）：

| 子缓存文件 | size（B） | sha256 |
|---|---:|---|
| `dyld_shared_cache_arm64e.symbols` | 870563840 | `f1077bf5cacd4a5f4c0df055f57853bf1d4e6314c23a49a06cc45aa71f180dd7` |
| `dyld_shared_cache_arm64e.01` | 87490560 | `108e00fc1482089ab6d4a5b68492cdb062253983df2c328059a348fbdc793cf7` |
| `dyld_shared_cache_arm64e.23` | 50397184 | `36578b9c1671c35b8e1c70162b5cdaec187c90435b4cda15c585e44148cd99b7` |
| `dyld_shared_cache_arm64e.35.dylddata` | 236716032 | `a1f3528db9e020cf7b8dfd027c676b0b045eda8e76d0693f9272876527fb3ef5` |
| `dyld_shared_cache_arm64e.36.dyldreadonly` | 116948992 | `b215c573803704a5e54bb93e8b211371820bc5633eaa41507e92fd364b097459` |
| `dyld_shared_cache_arm64e.37.dyldlinkedit` | 187203584 | `380222f3cab1ed501f7189effcf7f399abd48be35707dd709ccb87fb72cd5012` |
| `dyld_shared_cache_arm64e.40` | 115638272 | `1bfaed875b3ecbb37d9b909f221533034b71c613223e7f795eefcc4d1589a607` |
| `dyld_shared_cache_arm64e.42` | 115097600 | `8d55c3620f55c3c40f5e702e701bff2c87e77dd4ec5bbb7894a42ff046ba2692` |
| `dyld_shared_cache_arm64e.46` | 115146752 | `c8bbb51f6d9d14e1968c56b39ce2c65a4e3ddb05f3dd8a432e98bee52e2a21de` |
| `dyld_shared_cache_arm64e.58` | 115032064 | `1803229b1f16fb28b94f57ea593afb7b73a1744aa9dfb0fb713641b7eb254f60` |
| `dyld_shared_cache_arm64e.66.dyldlinkedit` | 331776000 | `fd1b355b2ad2500a9ad6a4b58dab68b336069df787b9b9b13b437ada389796c0` |

`MTLCompilerService` 独立 executable 实测 `66672` B、sha256 `d2cc8fcb7b6ca06cfd1f1af11cdab588b574846d4b07fd8675355f70289926c5`。TurnipMetal 只读参考快照 pin `c84ebbe5011923757825a0e3c980fcba08983913`，`compiler/plugin.cpp` sha256 `2e38eb102616744aadccb4808890f0ee7adaa31c63e783f358e0a951f70111f2`（62 行，下列原型均按该源码行号抄录）。

---

## 问题①：Metal 驱动加载链

### `getMetalPluginClassForService` 反汇编摘要（confirmed-static）

`_getMetalPluginClassForService` 位于 `/System/Library/Frameworks/Metal.framework/Metal`（base VA `0x1826e7000`，`__TEXT` size `0x25a680`，子缓存 `.01` 文件偏移 `0x2673f84`），函数边界 `0x1826f7f84`–`0x1826f80b8`（size `0x134`，下一条 local nlist 符号为 `-[MTLIOAccelServiceGlobalContext init]`）。关键指令（12 条）：

```text
0x1826f7f84: pacibsp
0x1826f7fac: bl 0x1853dbf20   ; IORegistryEntryCreateCFProperty stub -> IOKit 0x18b6f8ca4
0x1826f7fb8: bl 0x1853dbb10   ; _CFGetTypeID stub -> CoreFoundation 0x182b97298
0x1826f7fc0: bl 0x1853dbbe0   ; _CFStringGetTypeID stub -> CoreFoundation 0x182be44bc
0x1826f7fe0: bl 0x18293e7a0   ; objc_msgSend$stringByAppendingPathComponent:
0x1826f7fec: bl 0x18293e7c0   ; objc_msgSend$stringByAppendingString:
0x1826f7ff8: bl 0x18292f960   ; objc_msgSend$bundleWithPath:
0x1826f8018: bl 0x1853dbf20   ; IORegistryEntryCreateCFProperty（第二个 key）
0x1826f8040: bl 0x18292faa0   ; objc_msgSend$classNamed:
0x1826f8074: bl 0x182939b00   ; objc_msgSend$principalClass
0x1826f8090: bl 0x182936880   ; objc_msgSend$isSubclassOfClass:
0x1826f81ac: bl 0x1826f7f84   ; 唯一直接 bl 调用者（位于 -[MTLIOAccelServiceGlobalContext init]）
```

- **函数体逻辑（confirmed-static）**：`x0` 为 IOKit service。先 `IORegistryEntryCreateCFProperty(service, CFSTR("MetalPluginName"), NULL, 0)`，要求结果为 CFString（`_CFGetTypeID == _CFStringGetTypeID`），否则返回 nil；用 NSString 方法把 `CFSTR("/System/Library/Extensions")` 与属性值 `stringByAppendingPathComponent:`，再 `stringByAppendingString:` `CFSTR(".bundle")`，调用 `[NSBundle bundleWithPath:]`（NSBundle 类引用经 GOT `0x1e6f7b060` -> class `0x1ed76df28` 解析为 `NSBundle`）；若 bundle 为 nil 返回 nil。再读取 `IORegistryEntryCreateCFProperty(service, CFSTR("MetalPluginClassName"), NULL, 0)`：类型为 CFString 时调用 `[bundle classNamed:属性值]`；若该属性不存在/类型不符/`classNamed:` 返回 nil，则回退 `[bundle principalClass]`。最后通过 GOT `0x1e72b4c10` 解析出的 `_MTLDevice` class（class object VA `0x1ed7adf20`）做 `[candidate isSubclassOfClass:_MTLDevice]`，真则返回候选类，否则 nil。
- **属性读取结论**：`MetalPluginName` 必读（`0x1ef37a508` 为 CFString 对象，长度 15）；`MetalPluginClassName` 为可选覆盖（`0x1ef37a568`，长度 20）。两者都是 **IOKit registry 属性 key**，不是 Metal 直接读取的 Info.plist 键。
- **`NSPrincipalClass`**：在 Metal/IOGPU 该加载代码的指令与 CFString 中**没有直接引用**；仅存在通过 `-[NSBundle principalClass]`（selector stub `0x182939b00`）的间接回退。`NSPrincipalClass` 字符串在共享缓存其它框架中出现，但本任务不把它当 Metal 直接读键（其 Foundation 语义与运行结果列入 open-item）。
- **调用者归属**：全缓存可执行映射 `bl`/`b` 扫描只找到 1 处调用（`bl` @ `0x1826f81ac`，`- [MTLIOAccelServiceGlobalContext init]` 内偏移 244），无 `b` 尾调用者。该调用位于 `IOIteratorNext` 循环内。

### 从 `IOAcceleratorES` 到插件设备对象实例化的完整顺序（confirmed-static）

关键控制流（12 条，跨 `init`/`processPending`）：

```text
0x1826f8108: bl 0x1853dbec0   ; IOMainPort stub -> IOKit 0x18b6fd7f4
0x1826f8138: bl 0x1853dbf50   ; IOServiceMatching stub -> IOKit 0x18b6ebc7c
0x1826f8148: bl 0x1853dbf40   ; IOServiceGetMatchingServices stub -> IOKit 0x18b6e5af4
0x1826f8198: bl 0x1853dbeb0   ; IOIteratorNext stub -> IOKit 0x18b6ec100
0x1826f81ac: bl 0x1826f7f84   ; getMetalPluginClassForService(service)
0x1826f81c8: bl 0x182934e60   ; objc_msgSend$initWithAcceleratorPort:deviceClass:
0x1826f81d8: bl 0x18292eae0   ; objc_msgSend$addObject:
0x1826f8274: bl 0x182939be0   ; objc_msgSend$processPendingCreateIOAccelServiceRequests
0x1826f82f0: bl 0x18292e860   ; objc_msgSend$acceleratorPort
0x1826f82fc: bl 0x182930f80   ; objc_msgSend$deviceClass
0x1826f8308: bl 0x182934e40   ; objc_msgSend$initWithAcceleratorPort:（单参）
0x1826f8314: bl 0x1826fc9d0   ; _MTLAddDevice（注册设备）
```

1. `-[MTLIOAccelServiceGlobalContext init]`（`0x1826f80b8`，size `0x14c`）执行 `IOMainPort`（stub -> `0x18b6fd7f4`）、`IOServiceMatching("IOAcceleratorES")`（C 字符串 VA `0x1828b7d92`，stub -> `0x18b6ebc7c`）、`IOServiceGetMatchingServices`（stub -> `0x18b6e5af4`；失败日志 CFString `0x1ef37a5a8`）；创建 NSMutableArray（`_objc_alloc_init`）并循环 `IOIteratorNext`。
2. 对每个 `IOAcceleratorES` service 调 `getMetalPluginClassForService`；返回非 nil 时 `alloc` `MTLIOAccelServiceDescriptor`（class object `0x1ed7acc10`），调用 `-[MTLIOAccelServiceDescriptor initWithAcceleratorPort:deviceClass:]`（selector stub `0x182934e60`，IMP `0x182740864`，size `0x6c`）把 service port 与插件 Class 存入对象，再 `addObject:` 到数组；循环结束 `IOObjectRelease`（stub -> `0x18b6ebc8c`）。
3. `_MTLRegisterDevices`（`0x1826f8204`，size `0xac`）`alloc_init` `MTLIOAccelServiceGlobalContext`（class object `0x1ed7acc60`），随后向它发送 `processPendingCreateIOAccelServiceRequests`（selector stub `0x182939be0` @ `0x1826f8274`）。
4. `-[MTLIOAccelServiceGlobalContext processPendingCreateIOAccelServiceRequests]`（`0x1826f82b0`，size `0x98`）遍历描述符数组：`objectAtIndexedSubscript:` -> `acceleratorPort`（`0x1826f82f0`）-> `deviceClass`（`0x1826f82fc`）-> `_objc_alloc`（libobjc `0x180135740`）-> 发送**单参 `initWithAcceleratorPort:`**（`0x1826f8308`，selector stub `0x182934e40`，selector 字符串 VA `0x1fba5ec10`）-> `_MTLAddDevice`（`0x1826fc9d0`）。因此插件设备类实际被实例化调用的是 `initWithAcceleratorPort:`，不是双参 `initWithAcceleratorPort:options:`。

### 初始化 selector 精确归属与类继承链（confirmed-static）

- `initWithAcceleratorPort:`：`_MTLDevice` IMP `0x1827fde50`（size `0x20`）；`MTLIOAccelDevice` IMP `0x18280ef8c`（size `0x180`）；`IOGPUMetalDevice` IMP `0x21c1d8fc8`（size `8`）。Metal 侧 selector stub `0x182934e40` 的 selref `0x1e72ba4d0` 解析到字符串 `initWithAcceleratorPort:`（`0x1fba5ec10`）；调用点 `0x1826f8308`。IOGPU 侧同 selector stub `0x21c205980`。
- `initWithAcceleratorPort:options:`：`IOGPUMetalDevice` IMP `0x21c1cdb40`（size `0x4d4`）实现该双参 selector（参数 `x2=port, x3=options`）；IOGPU selector stub `0x21c2059a0`，selref `0x261a67ff0` 解析到字符串 `initWithAcceleratorPort:options:`（`0x1fb391a90`）。全缓存无直接 `bl` 调用该 stub；它是一个 **thunk 尾分支**：
  ```text
  0x21c1d8fc8: mov x3, #0x0
  0x21c1d8fcc: b 0x21c2059a0  ; -[IOGPUMetalDevice initWithAcceleratorPort:] -> options stub，options=0
  ```
  即 `IOGPUMetalDevice` 的单参方法把 `initWithAcceleratorPort:` 转发给 `initWithAcceleratorPort:options:`，`options=0`。
- `initWithAcceleratorPort:deviceClass:`：仅 `MTLIOAccelServiceDescriptor`（IMP `0x182740864`），是描述符携带器，不是设备初始化入口。
- ObjC 元数据（`__objc_classlist` + `class_ro_t`）解析出的继承链：`_MTLDevice`（class VA `0x1ed7adf20`）superclass `NSObject`（`0x1ed753c18`）；`MTLIOAccelDevice`（`0x1ed7ad2c8`）直接继承 `_MTLDevice`；`IOGPUMetalDevice`（`0x268a31148`，IOGPU）也直接继承 `_MTLDevice`（不是 `MTLIOAccelDevice`）；`MTLIOAccelServiceDescriptor`（`0x1ed7acc10`）与 `MTLIOAccelServiceGlobalContext`（`0x1ed7acc60`）直接继承 `NSObject`。`getMetalPluginClassForService` 只强制候选类为 `_MTLDevice` 子类。
- IOGPU 另有符号 `+[IOGPUMetalDevice registerService:]`（`0x21c1d8ae8`，size `0x16c`）内含一份内联的 `MetalPluginName`/`MetalPluginClassName` 路径与类查找逻辑（`0x21c1d8b18` 读属性、`0x21c1d8c00` 检查 `isSubclassOfClass:` 指向 GOT `0x261a67040` 解析出的 `IOGPUMetalDevice`、`0x21c1d8c14` 单参 init、`0x21c1d8c24` `_MTLAddDevice`）；其调用者未找到直接 `bl`/`objc_msgSend$registerService:`（列入 open-item）。

### 给 B1 自研 `driver` 的结论清单

- **Info.plist / bundle 规则（有静态代码证据）**：bundle 必须位于 `/System/Library/Extensions/` 下，文件名规则为 `<MetalPluginName 属性值>.bundle`；Metal 由 IOKit `IOAcceleratorES` service 的 `MetalPluginName` 构造该路径。类选择优先级：若 service 有字符串类型 `MetalPluginClassName` 属性，则 `[bundle classNamed:<className>]`；否则/失败用 `[bundle principalClass]`；最终必须满足 `isSubclassOfClass:_MTLDevice`。`MetalPluginName`/`MetalPluginClassName` 应视为 IOKit service 属性，而不是 Metal 直接查的 Info.plist key。
- **B1 基类建议**：最小必需基类是 `_MTLDevice` 子类并实现 `initWithAcceleratorPort:`。若要兼容 IOGPU 的注册路径（`+[IOGPUMetalDevice registerService:]` 要求 `IOGPUMetalDevice` 子类），可选 `IOGPUMetalDevice` 作为基类（它也是 `_MTLDevice` 子类，且单参 `initWithAcceleratorPort:` 自动转发 options=0）。无法纯静态确认运行时是否还要求额外协议/selector；标 open-item。
- **Info.plist 通用键（待真机验证，不作为已证事实）**：`NSPrincipalClass`（仅通过 `-[NSBundle principalClass]` 回退路径间接受益）、`CFBundleIdentifier`、`CFBundleExecutable`、`CFBundlePackageType` 等属于 NSBundle/CFBundle 通用约定，本任务未静态解析 Foundation 的 `principalClass` 实现，也未在真机验证自定义 bundle 的签名/加载。
- **entitlement/路径限制线索**：在 Metal/IOGPU 加载代码中未发现显式 entitlement 检查；共享缓存字符串扫描未发现以 `com.apple.private` 开头且含 Metal/GPU/Accel/Compiler 的 entitlement key 字符串（仅发现 bundle identifier 类字符串）；**不能据此断言 AMFI 已放宽或无需 entitlement**，列入 open-item。
- **编译器插件路径限制（同源证据，供 B1 compiler 使用）**：`MTLCompilerPluginInterface::init` 以 `validPathPrefixes = {"/System/Library/Extensions/", "/System/Library/PrivateFrameworks/"}` 和 `validPluginSuffixes = {".framework", ".bundle"}` 校验 `pluginPath`（字符串 VA `0x253f80d65`/`0x253f80d81`，`0x253f80da4`/`0x253f80daf`；向量 VA 32023 `0x269276f20`/`0x269276f50`，32024 `0x269277608`/`0x269277638`）。驱动 bundle 本身则由 Metal 固定拼接 `/System/Library/Extensions/` 前缀。
- **问题① open items**：`NSPrincipalClass` 的实际 Foundation 解析、`MetalPluginName`/`MetalPluginClassName` 在 raphael `IOAcceleratorES` service 上的真实值（当前缓存无法给出）、AMFI/签名/entitlement 强制力、`IOGPUMetalDevice registerService:` 的真实调用者、自定义 `.bundle` 运行时是否会被 Metal/IOGPU 接受。建议最小探针：真机只读 `ioreg`/IOKit dump 读 `IOAcceleratorES` 属性与现有插件 bundle 的 `Info.plist`/entitlements；用户确认后以 `fastboot boot` RAM-only 镜像和已签名最小 `_MTLDevice` 诊断 bundle 在 `initWithAcceleratorPort:` 打点观测。

---

## 问题②：Metal 4 预检复核（confirmed-static）

对全部 69 个 dyld 共享缓存文件（合计 `5122335914` B，未筛选子缓存）做全字节扫描，8 个公共 Metal 4 类/协议名计数全部为 **0**：

| 名字 | 字节计数 |
|---|---:|
| `MTL4CommandQueue` | 0 |
| `MTL4CommandBuffer` | 0 |
| `MTL4Compiler` | 0 |
| `MTL4CommandAllocator` | 0 |
| `MTL4RenderCommandEncoder` | 0 |
| `MTL4ComputeCommandEncoder` | 0 |
| `MTL4ArgumentTable` | 0 |
| `MTLTensor` | 0 |

**结论**：iOS 18.7.8 无公共 Metal 4 API；B1 `driver` 必须面向 **Metal 3 代际**，不引入 `MTL4*`/`MTLTensor` 或 macOS 26/27 的 Metal 4 协议与头文件依赖。（复核方法与 T-M3-PRE-01 §5.3 相同，本任务独立执行 69 文件全量计数。）

---

## 问题③：MTLCompiler 插件 ABI

### 共享缓存中路径含 `MTLCompiler` 的 dylib 映像与导出表（confirmed-static）

按页对齐扫描全部子缓存 `0xfeedfacf` 头并解析 `LC_ID_DYLIB`，得到 3 个路径含 `MTLCompiler` 的 dylib（均在共享缓存中，无磁盘独立可执行文件）：

| dylib 路径 | base VA | `__TEXT` size | 子缓存文件/文件偏移 | 导出 trie 导出总数 | `_MTLCompiler*` 导出 |
|---|---|---:|---|---:|---|
| `/System/Library/PrivateFrameworks/MTLCompiler.framework/libMTLCompilerHelper.dylib` | `0x218b24000` | `0x20c8` | `.40` @ `0x6dd0000` | 2（`_createCompilerHelper`、`_deleteCompilerHelper`） | 0 |
| `.../MTLCompiler.framework/Versions/32023/MTLCompiler` | `0x253ebd000` | `0xc8240` | `.58` @ `0x4939000` | 4 | 0（实际导出 4 个 `_MTLCodeGenService*`） |
| `.../MTLCompiler.framework/Versions/32024/MTLCompiler` | `0x253f86000` | `0xb9f00` | `.58` @ `0x4a02000` | 4 | 0（实际导出 4 个 `_MTLCodeGenService*`） |

- **32023 与 32024 是两份独立 Mach-O**：各有独立 `mach_header_64`、`__TEXT`/`__DATA_CONST`/`__AUTH_CONST`/`__DATA`/`__DATA_DIRTY` 段地址（32023 base `0x253ebd000`、32024 base `0x253f86000`），磁盘 `MTLCompiler.framework/Versions/{32023,32024}/` 只有 `Info.plist` 与 `libmetal_boundscheck.a`，主二进制只在共享缓存。两者各自导出 trie 的 4 个符号 VA 不同：
  - 32023：`_MTLCodeGenServiceBuildRequest` `0x253f53520`、`_MTLCodeGenServiceCreate` `0x253f447f0`、`_MTLCodeGenServiceDestroy` `0x253f4485c`、`_MTLCodeGenServiceSetPluginPath` `0x253f4489c`。
  - 32024：`_MTLCodeGenServiceBuildRequest` `0x253f86db0`、`_MTLCodeGenServiceCreate` `0x25400e18c`、`_MTLCodeGenServiceDestroy` `0x25400e1f8`、`_MTLCodeGenServiceSetPluginPath` `0x253f8b308`。
  - 导出 VA 已用 `llvm-objdump-18` 抽样反汇编确认是合理代码（例如 `0x253f53520: pacibsp; sub sp, sp, #0x90` 等），非假 VA。
- **重要事实修正（confirmed-static）**：32023/32024 自身导出的不是 `_MTLCompiler*`，而是上述 4 个 `_MTLCodeGenService*`。6 个 `_MTLCompiler*` 插件入口字符串位于它们 `__TEXT,__cstring`（32023：`0x253f80db7`–`0x253f80e43`；32024：`0x25403c0ba`–`0x25403c146`），由 `MTLCompilerPluginInterface::init` 通过 `dlsym` 从外部插件解析。
- **6 个 `_MTLCompiler*` 的真实导出者是两个 Apple 自家编译插件 dylib**（全 3860 个缓存映像、共 `2943948` 个 export trie 导出全量扫描，只有以下两个 dylib 导出这些名字）：
  - `/System/Library/PrivateFrameworks/AGXCompilerCore.framework/AGXCompilerCore`（base `0x1ca947000`，`.23` @ `0x24bb000`，总导出 38）：`_MTLCompilerCreate` `0x1ca9baf0c`、`_MTLCompilerDelete` `0x1ca9bafe8`、`_MTLCompilerBuildRequest` `0x1ca9bb0f8`、`_MTLCompilerBuildRequestWithOptions` `0x1ca947c10`、`_MTLCompilerBuildRequestWithSerializedBitcode` `0x1ca9bb09c`、`_MTLCompilerReleaseReply` `0x1ca9aa004`。
  - `/System/Library/PrivateFrameworks/AGXCompilerCore-S2A8.framework/AGXCompilerCore-S2A8`（base `0x22a033000`，`.46` @ `0x364f000`，总导出 16）：同 6 名，VA 为 `0x22a04a5b8`、`0x22a04a694`、`0x22a04a8b8`、`0x22a04a698`、`0x22a04a85c`、`0x22a04a948`。

### `MTLCompilerService.xpc` 的 dlopen 选择逻辑（confirmed-static）

`MTLCompilerService` 的 `CompilerPluginInterface::CompilerPluginInterface(int)`（VA `0x100001e1c`）按构造函数整数参数严格二选一 dlopen（无顺序回退/无重试）：

```text
0x100001e3c: mov w9, #0x7d17
0x100001e40: cmp w1, w9
0x100001e44: csel x8, x8, xzr, eq       ; x8 为 32023 路径（VA 0x100002a15）
0x100001e50: mov w10, #0x7d18
0x100001e54: cmp w1, w10
0x100001e58: csel x0, x9, x8, eq        ; x9 为 32024 路径（VA 0x100002a68）
0x100001e5c: mov w1, #0x5
0x100001e60: bl 0x1000024a4             ; dlopen(path, RTLD_LAZY|RTLD_LOCAL；import stub)
```

- 参数来源：XPC 消息键 `llvmVersion`（字符串 VA `0x1000028a5`）在 `MTLCompilerServiceHandleEvent` block 中读取（`0x100000d3c` 调用 XPC 字典 int64 访问器，返回存 `w22`），经捕获块 `0x100001d10`（`0x100001d48: ldr w1,[x21,#0x28]`）传入 `MTLConnectionCtx::MTLConnectionCtx(int, std::string const&)`（`0x100001d84`），再在 `0x100001dd4` 调 `CompilerPluginInterface` 构造。故 `0x7d17` = 32023、`0x7d18` = 32024 的选择由请求 `llvmVersion` 数值决定，不是固定先试 32023 失败再试 32024。
- 失败路径：dlopen 失败日志格式串在 `0x100002c24`；`dlopen` / `dlsym` 的 4 个 CodeGenService 符号名在 `0x100002abb`、`0x100002ad3`、`0x100002aec`、`0x100002b0a`。`pluginPath` 键字符串 VA `0x1000028ce`（由 `0x100000dec` 读取）用于向后续 CodeGenService 传递插件路径。

### 6 个 `_MTLCompiler*` 入口的寄存器/参数/返回与 TurnipMetal `compiler/plugin.cpp` 对照

TurnipMetal 源码原型（`compiler/plugin.cpp`，sha256 见上）：
- L22–29 `void *MTLCompilerCreate(const void *targetData, size_t size)`；L31 `void MTLCompilerDelete(void *plugin)`；
- L33–34 `int MTLCompilerBuildRequestWithSerializedBitcode(void *opaque, const void *keyBytes, size_t keySize, uint32_t, const void *bitcode, size_t bitcodeSize, const void **binary, size_t *binarySize, const void **statistics, size_t *statisticsSize, const void **compileTime, size_t *compileTimeSize, const char **error)`；
- L62 `void MTLCompilerReleaseReply(void *plugin)`；TurnipMetal 未实现 `MTLCompilerBuildRequest` / `MTLCompilerBuildRequestWithOptions`。

| 入口 | iOS 证据（AGXCompilerCore + S2A8 均同形） | 返回/`x8` sret | 与 TurnipMetal 对照 |
|---|---|---|---|
| `_MTLCompilerCreate` | `x0=targetData, x1=size`；`0x1ca9baf30 ldp w19,w22,[x0]`、`0x1ca9baf34 ldr w23,[x0,#8]`、`0x1ca9baf38 add x24,x0,#0xc`、`0x1ca9baf5c add w8,w22,w23`、`0x1ca9baf60 add w8,w8,#0xc`、`0x1ca9baf6c subs x2,x21,x8`；返回 `x0` 指针 | `x0` 指针；**无 `x8` sret** | 参数槽位一致（2 参数），但语义不同：iOS 读取 12 字节头 + 两段变长 payload（`0xc+w22+w23`），TurnipMetal 仅按 `size==4` 读 4 字节 `chipID`；targetData 布局为 open-item |
| `_MTLCompilerDelete` | `x0=plugin`；两个 dylib 都在入口直接尾分支到内部析构（AGXCore `0x1ca9bafe8: b 0x1ca9ba9a0`；S2A8 `0x22a04a694: b 0x22a04785c`）；调用者 `MTLCompilerPluginInterface::~...` 以 `ldr x8,[this+8]; blraaz x8` 传 `x0=[this+0x70]` | `void` | 1 个参数 `x0`，与 L31 一致 |
| `_MTLCompilerBuildRequest` | `x0=plugin`；`x1..x5` 为输入数据/长度槽；`x6` 为输出指针（`0x1ca9bb10c: mov x19,x6`，成功/失败都 `str ... ,[x19]`）；`x7` 在 prologue 未读取；`0x1ca9bb0e4: mov w0,#0x1`；S2A8 `0x22a04a8cc mov x19,x6` 同形 | 返回 `int w0`（0/1）；**无 `x8` sret** | TurnipMetal 无此入口；精确输入类型/调用约定 open-item |
| `_MTLCompilerBuildRequestWithOptions` | `x0=plugin`，`x1..x6` 输入，另有 4 个栈指针参数（`0x1ca947c50: ldp x28,x27,[x29,#0x20]` 等，`[sp+0..+24]`）；`x7` 未在 prologue 读取；`0x1ca947c60` 调内部实现；返回 `int w0` | 返回 `int w0`（0/1）；**无 `x8` sret** | TurnipMetal 无此入口；精确类型/输出映射 open-item |
| `_MTLCompilerBuildRequestWithSerializedBitcode` | 13 参数：`x0..x7` + 5 个栈槽；`x6/x7` 与 arg9..arg12 为 6 个输出指针，arg13 为 `const char** error`；`x8` 在 prologue 从栈 arg10 载入而非隐式 sret；返回 `int w0`（1=失败）；见下段 | 返回 `int w0`；**无 `x8` sret** | 13 槽位/类型宽度与 L33–34 完全对应（keyBytes/keySize/uint32/bitcode/bitcodeSize/6 outputs/error），见下方细节 |
| `_MTLCompilerReleaseReply` | `x0=plugin` 唯一参数；**不读取 `x1`**；两个 dylib 都释放 `[plugin+0]`、`[plugin+0x10]` 并清零 24 B 后返回；调用者只设 `x0=[interface+0x70]` | `void` | **1 个参数**，与 L62 一致（不是 `plugin+reply` 双参） |

**`_MTLCompilerBuildRequestWithSerializedBitcode` 关键指令（11 条，AGXCompilerCore `0x1ca9bb09c`；S2A8 `0x22a04a85c` 同形）**：

```text
0x1ca9bb0b0: ldp x10, x19, [x29, #0x28]  ; x10=arg12, x19=arg13（error 输出指针）
0x1ca9bb0b4: ldp x9, x8, [x29, #0x10]    ; x9=arg9, x8=arg10（栈输出指针）
0x1ca9bb0b8: ldr x11, [x29, #0x20]       ; x11=arg11
0x1ca9bb0bc: str xzr, [x11]
0x1ca9bb0c0: str xzr, [x9]
0x1ca9bb0c4: str xzr, [x6]               ; arg7
0x1ca9bb0c8: str xzr, [x10]
0x1ca9bb0cc: str xzr, [x8]
0x1ca9bb0d0: str xzr, [x7]               ; arg8
0x1ca9bb0e0: str x0, [x19]               ; *arg13 = 构造的错误字符串
0x1ca9bb0e4: mov w0, #0x1                ; 返回 int 1
```

即 Apple 观察到的 AGX 实现对 serialized-bitcode 路径清零 6 个输出槽、写 `*arg13` 错误串并返回 1，**未读取 `x1..x5`**；该实现是否真正用于运行时路径、serialized bitcode 格式与返回值语义需真机/动态探针确认（open-item）。`x8` 在此函数中是栈 arg10 的装载目标，不是 sret 指针。

调用者侧 `MTLCompilerPluginInterface::compilerBuildRequest(bool, unsigned int, void const*, unsigned long, unsigned int, void const*, BackendCompilationOutput&)`（32023 VA `0x253f52b64`）准备参数的关键指令（8 条）：

```text
0x253f52bb8: ldp x4, x8, [x23, #0x8]
0x253f52bbc: subs x5, x8, x4              ; bitcode/序列化模块 bytes ptr + size -> x4/x5
0x253f52bc4: ldr x8, [x24, #0x50]         ; plugin SerializedBitcode 函数指针
0x253f52bfc: mov x1, x21                  ; const void* 参数 -> x1
0x253f52c00: mov x2, x20                  ; size_t 参数 -> x2
0x253f52c04: mov x3, x22                  ; uint32_t 参数 -> x3
0x253f52c08: mov x6, x19                  ; BackendCompilationOutput* 输出基址 -> x6
0x253f52c0c: blraaz x8                    ; 调用 SerializedBitcode 入口
```

栈参数在 `0x253f52bf0`/`0x253f52bf8` 等准备为 `out+0x20, out+0x28, out+0x30, out+0x38, out+0x10`，与 TurnipMetal 的 `statistics/statisticsSize/compileTime/compileTimeSize/error` 6 输出+错误槽顺序一致。`w2` 与 `0x7d17` 的比较在 `0x253f52b9c`（`mov w8,#0x7d17; cmp w2,w8`）。

**`MTLCompilerReleaseReply` 参数个数结论（confirmed-static）**：iOS 18.7.8 的 `MTLCompilerReleaseReply` 是 **1 个参数（仅 `x0=plugin`）**，Apple 两个实现（AGXCompilerCore `0x1ca9aa004`、S2A8 `0x22a04a948`）都只在 `x0` 上操作、完全不读 `x1`；系统调用者也只加载函数指针 `[interface+0x10]` 与参数 `x0=[interface+0x70]` 后 `blraaz`（调用点 `0x253f4e2f0`/`0x253f4e2f8`、`0x253f4e5d0`/`0x253f4e5d8`、`0x253f57bc4`/`0x253f57bcc`）。因此 TurnipMetal `plugin.cpp:62` 的 1 参数签名与 iOS 一致，不需要 `plugin + reply` 双参。

`MTLCompilerReleaseReply` 与调用者关键指令（AGXCore 0x1ca9aa004；S2A8 精确对应地址 `0x22a04a95c`/`0x22a04a964`/`0x22a04a96c`/`0x22a04a970`）：

```text
0x253f4e2f0: ldr x8, [x19, #0x10]   ; ReleaseReply 函数指针
0x253f4e2f4: ldr x0, [x19, #0x70]   ; plugin 实例（唯一实参）
0x253f4e2f8: blraaz x8
0x1ca9aa018: ldr x0, [x0]
0x1ca9aa020: ldr x0, [x19, #0x10]
0x1ca9aa028: stp xzr, xzr, [x19]
0x1ca9aa02c: str xzr, [x19, #0x10]
```

### `bitcodeVersion`、`serviceFlags`/`openGLServiceFlags` 与 `validPathPrefixes`/`validPluginSuffixes`

- **`bitcodeVersion` 常量实测**：`0x7d17`（=32023）、`0x7d18`（=32024）均在代码中以 `mov w?, #imm` 立即数出现：
  - `MTLCompilerService`：`0x100001e3c`（`0x7d17`）、`0x100001e50`（`0x7d18`），紧邻 dlopen 路径选择；
  - 32023 `MTLCompiler`：`0x253f52b9c`（`compilerBuildRequest` 与 `w2` 比较 `0x7d17`）、`0x253f46ccc`（`getSerializedModule`）、`0x253f4d5d4`、`0x253f4fee0`；
  - 32024 `MTLCompiler`：`0x253f96090`（`compilerBuildRequest` 比较 `0x7d17`）、`0x253f95c0c`、`0x25400eba8`、以及 `0x254013df0` 的 `mov w8, #0x7d18`；
  - `AGXCompilerCore`：`0x1ca9b874c`、`0x1caae8b24`、`0x1caae9a44` 三处 `0x7d17`；`AGXCompilerCore-S2A8`：`0x22a04535c` 一处 `0x7d17`；`Metal.framework` 也有 15 处 `0x7d17`/`0x7d18` 立即数，`IOGPU.framework` 无。
- **`serviceFlags`/`openGLServiceFlags`**：全 69 文件字符串扫描 `openGLServiceFlags` 为 0 命中；`serviceFlags` 仅命中 `.13`/`.36`/`.50`/`.symbols` 的通用字符串，未定位到与 TurnipMetal `shader_abi.h` 位定义（`1<<3|1<<4|1<<8` 等）对应的指令/位测试证据；**标 open-item**，不把 macOS 位值当 iOS 事实。
- **`validPathPrefixes` / `validPluginSuffixes` 逻辑（confirmed-static）**：`MTLCompilerPluginInterface::init`（32023 VA `0x253f53768`；32024 对应 `0x254016c80`）先判断路径是否为 `simulatorDummyPlugin`（字符串 `0x253f80d50`），否则懒初始化两个 `std::vector<std::string>`：`validPathPrefixes` 包含 `/System/Library/Extensions/` 与 `/System/Library/PrivateFrameworks/`（`0x253f53dd4`/`0x253f53de8` 初始化），`validPluginSuffixes` 包含 `.framework` 与 `.bundle`（`0x253f53e40`/`0x253f53e54` 初始化）；随后校验路径前缀/后缀并 `dlopen(path,5)`、依次 `dlsym` `MTLCompilerCreate`、`MTLCompilerDelete`、`MTLCompilerBuildRequestWithOptions`（失败才回退 `MTLCompilerBuildRequest`）、`MTLCompilerBuildRequestWithSerializedBitcode`、`MTLCompilerReleaseReply`，另按需 dlsym 5 个 AIRNT 符号。静态局部符号 `validPathPrefixes`/`validPluginSuffixes` 的 32023 地址为 `0x269276f20`/`0x269276f50`（guard `0x269276f10`/`0x269276f18`），32024 为 `0x269277608`/`0x269277638`。

### 可写入 C 头文件的契约项 vs 必须真机验证的 open items

**可直接写入 C 头/注释的契约项（confirmed-static）**：
1. 入口名共 6 个；`_MTLCompilerCreate(const void *targetData, size_t size)`（x0/x1，返回 x0 指针）；`_MTLCompilerDelete(void *plugin)`（x0）；`_MTLCompilerBuildRequest`/`_MTLCompilerBuildRequestWithOptions` 存在且返回 `int`，不使用 `x8` sret；`_MTLCompilerBuildRequestWithSerializedBitcode` 13 参槽位（x0..x7 + 栈 5 槽，6 个输出指针 + 第 13 槽 `const char** error`，返回 int，无 `x8` sret）；`_MTLCompilerReleaseReply(void *plugin)` 单参 x0，不读 x1。
2. `MTLCompilerService` 以 `llvmVersion` 的 `0x7d17`/`0x7d18` 严格选择 32023/32024 `MTLCompiler` 路径，无回退序列；调用 `dlopen(path, 5)`。
3. `MTLCompilerPluginInterface::init` 的路径前缀/后缀白名单（两个 prefix、两个 suffix）与 dlsym 名称序列。
4. Metal 驱动加载：IOKit service 名 `IOAcceleratorES`；属性 `MetalPluginName`/`MetalPluginClassName`；bundle 路径 `/System/Library/Extensions/<MetalPluginName>.bundle`；候选类需为 `_MTLDevice` 子类；插件设备经由单参 `initWithAcceleratorPort:` 实例化；`IOGPUMetalDevice` 单参转发到 `initWithAcceleratorPort:options:` 且 `options=0`。
5. Metal 3 代际：8 个公共 Metal 4 名字均 0 命中。

**必须留待真机最小探针的 open items（不实现探针、不触机）**：
- `MetalPluginName`/`MetalPluginClassName` 在 raphael 真机 `IOAcceleratorES` service 上的实际值、插件 bundle 的 `Info.plist` 精确键与 `NSPrincipalClass`/`classNamed:` 运行时解析；
- AMFI/代码签名/entitlements 对自研 `_MTLDevice` bundle 与 compiler plugin 的强制力（当前缓存无 entitlement key 证据，不能假设放宽）；
- `IOGPUMetalDevice registerService:` 的真实调用者与是否被 Metal 使用；
- `targetData` 12 字节头+两段 payload 的实际结构/字段与 chipID 位置（A640 对应值）；
- `MTLCompilerBuildRequest` / `WithOptions` 的精确输入输出类型语义、`SerializedBitcode` 是否被系统真实使用及成功路径；
- `serviceFlags`/`openGLServiceFlags` 位语义、a640 的 `chipID`/`ucheTrapBase`、`pluginPath` 运行时来源与 32023/32024 实际选择结果。
- 建议最小探针：真机获授权后只读 dump IOAcceleratorES IOKit 属性与现有插件 entitlements；RAM-only 诊断 bundle（子类 `_MTLDevice` 实现 `initWithAcceleratorPort:` 打点）与最小 compiler 诊断插件（记录 `MTLCompilerCreate` 收到的 `(targetData,size)` 及 `compilerBuildRequest` 实际调用的入口/实参、`ReleaseReply` x1 值），配合 `llvmVersion` 抓取确认 32023/32024 分支。

---

## 未测 / open items 汇总

- 本任务未接触真机、未运行任何 Apple 二进制、未做运行时加载/AMFI/签名验证；以上全部为共享缓存静态指令/导出/元数据证据。
- 问题① open items：`NSPrincipalClass` 运行时语义、IOAcceleratorES service 属性真实值、entitlement/AMFI 强制力、`IOGPUMetalDevice registerService:` 调用者、自定义 bundle 的完整 Info.plist/可加载性。
- 问题③ open items：`targetData` 布局、`MTLCompilerBuildRequest`/`WithOptions` 精确类型、`SerializedBitcode` 运行时使用与语义、`serviceFlags`/`openGLServiceFlags` 位含义、`pluginPath` 来源与实际 32023/32024 选择、`llvmVersion` 与 Metal 请求对应关系。
- 问题② 无遗留（8 名全 0）。

## 复现方法摘要与清理确认

- 临时提取：`7z x -y -o<tmp> artifacts/rootfs/0.1.0/rootfs-base-0.1.0.img 'raphael/private/preboot/Cryptexes/OS/System/Library/Caches/com.apple.dyld/*' 'raphael/System/Library/Frameworks/Metal.framework/*' ...`；`.symbols` 等大文件提取后逐一核对 size 与 sha256（7z 可能报 HFS Data Error rc=2，仅当 size+sha256 完全匹配才采用）。解析全部用 Python `mmap(ACCESS_READ)` + 只读字节切片；反汇编使用 `llvm-objdump-18 -d --arch=arm64` 的 4096 B 对齐 Mach-O 包装切片（只读临时文件，不 `exec`/`dlopen` 任何 Apple 二进制）。
- 关键脚本与日志副本归档在 `调试记录/2026-12-31-gpu-metal-spi/`（`scripts/`、`logs/`、`README.md`、`结论.md`、`commands.txt`），不入 git。临时 GB 级提取目录（`/tmp/opencode/tm3pre02`）在任务完成前删除，已确认无残留。
- 主机验证：`python3 -m unittest -v tests.test_gpu_ios18_spi_contract`（12 个测试：语义/报告校验 + 10 个篡改变异/子进程负例 + 报告白名单负例，详见证据日志）；`./tools/check` 全绿（在合并 `main` 基线后执行）；`python3 tools/tasks validate` 通过。
