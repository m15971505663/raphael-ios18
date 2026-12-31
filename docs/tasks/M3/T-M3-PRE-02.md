# T-M3-PRE-02 — iOS 18.7.8 Metal 驱动加载机制与 MTLCompiler 插件 ABI 受控静态取证

- **状态**：done
- **依赖**：无（纯主机只读静态取证，可在独立 worktree 并行；前置背景见 `docs/gpu-pre-research.md` §5 与 ADR-0004 B1）
- **证据**：功能提交 `d31cbc8`（分支 HEAD `9a60ae5`），经主控 `--no-ff` 合并入 `main`（合并提交后 `docs/gpu-metal-ios18-spi-forensics.md`、`tests/gpu_ios18_spi_contract.json`、`tests/test_gpu_ios18_spi_contract.py` 3 个白名单新文件入库）；合并后干净 `main` 上 `./tools/check` 全绿（849 tests across 67 modules）、`python3 tools/evidence --check` 与 `python3 tools/tasks validate --check-board` 通过；主控直接从原始 rootfs 只读抽取独立复核了子缓存映射（83 条全对）、`LC_ID_DYLIB` 归属、CFString/selector 指针解码、`initWithAcceleratorPort:` 调用点、`IOGPUMetalDevice` thunk、`SerializedBitcode` 与 `ReleaseReply` 反汇编和 `MTLCompilerService` dlopen 块，全部逐字一致；临时 GB 级提取物已清理。证据归档 `调试记录/2026-12-31-gpu-metal-spi/`。
- **未测/遗留**：纯静态证据，未接触真机/未做运行时加载或 AMFI/entitlement 验证。已确认关键修正：`MTLCompiler.framework` `Versions/{32023,32024}` 各导出 4 个 `_MTLCodeGenService*` 而不导出 `_MTLCompiler*`；6 个 `_MTLCompiler*` 由 Apple `AGXCompilerCore` 与 `AGXCompilerCore-S2A8` 导出并经 `MTLCompilerPluginInterface::init` 按路径前缀/后缀白名单 `dlopen`+`dlsym` 解析；驱动加载读取 `IOAcceleratorES` 服务 IOKit 属性 `MetalPluginName`/`MetalPluginClassName` 拼 `/System/Library/Extensions/<MetalPluginName>.bundle`，要求 `_MTLDevice` 子类并以单参 `initWithAcceleratorPort:` 实例化；`MTLCompilerReleaseReply` 为 1 参 `x0` 不读 `x1`，`BuildRequestWithSerializedBitcode` 13 槽无 `x8` sret。open items 与最小真机探针建议见报告末尾及 §问题①/③。
- **目标**：在 `T-M3-PRE-01` 静态符号/字符串存在性结论之上，用**受控反汇编与调用点/数据结构分析**把 iOS 18.7.8 的两个 B1 用户态 ABI 黑盒尽量推进到“有指令地址与交叉引用证据支撑”的程度：
  1. `Metal.framework` / `IOGPU.framework` 驱动插件加载链：读什么 IOKit 属性、拼什么 bundle 路径/后缀、通过哪个类与哪个精确 selector 实例化驱动设备对象（`initWithAcceleratorPort:` 还是 `initWithAcceleratorPort:options:`，分别属于哪个类）、自研 `driver` 的基类与 `Info.plist` 最小键、路径/entitlement 约束线索；
  2. `MTLCompilerService.xpc` 与 `MTLCompiler` 编译插件 ABI：`Versions/32023` 与 `Versions/32024` 两份框架在共享缓存与磁盘上的真实存在/加载关系、选择 dlopen 哪个版本目录的条件、全部 `_MTLCompiler*` 导出名及其所属 dylib/VA，以及 `MTLCompilerCreate` / `MTLCompilerDelete` / `MTLCompilerBuildRequestWithSerializedBitcode`（含另两个 `BuildRequest` 变体）/ `MTLCompilerReleaseReply` 在 iOS 18.7.8 的实参寄存器/结构大小/返回值使用证据（尽可能对照系统侧 caller 或缓存内自带插件实现，与 TurnipMetal macOS 4 入口逐项对比哪些相同、哪些不同）；
  3. 产出机器可读、可在**无 Apple 私有输入的普通 CI 主机**上运行且带负例测试的契约事实文件，作为后续 B1 自研 `driver` / `compiler` 卡的输入边界（未证实项必须显式标 `open-item` 并写清解锁路径，严禁编造或把 macOS 签名直接当 iOS 事实）。
- **一句话边界**：纯主机只读静态分析；不进真机、不运行任何 Apple 二进制、不整盘挂载/重建 rootfs、不提交任何 Apple 二进制/代码字节转储，不改仓内任何既有源码或状态文件。

## 范围（允许新建的文件白名单，仅以下 3 个新文件；不修改任何既有文件）

- 新建 `docs/gpu-metal-ios18-spi-forensics.md`（中文取证报告，唯一报告文件）：
  - 顶部写明任务、日期、输入来源（仓库内相对路径 `artifacts/rootfs/0.1.0/rootfs-base-0.1.0.img`，gitignored T-M2-18 rootfs 镜像，size 503,224,184,832 B；由私有 iOS 18.7.8 IPSW 构建，报告只写脱敏来源与缓存文件 size/sha256，**不写 `/home/...` 绝对路径、不写真实序列号/UDID**）、使用工具的精确版本（`7z` 版本、`llvm-objdump-18 --version`、`python3` 与 `capstone` 版本如用到）；
  - **问题①（加载链）**：逐项给结论 + 证据等级（`confirmed-static` 或 `open-item`）+ 精确 VA、所在子缓存文件、所属 dylib、关键调用点地址与符号/字符串解析结果：
    - `getMetalPluginClassForService`（已知 VA 线索 `0x1826f7f84` 位于 `.01` 映射内，须自行复核函数边界）反汇编摘要与所有调用它的代码位置（可用 `bl` 目标扫描找出调用者，再归属到函数/dylib）；它返回什么类、读取哪个 IOKit 属性（`MetalPluginName` / `MetalPluginClassName` 哪个被使用、还是 fallback 关系）；
    - 从 `IOAcceleratorES` / `IOServiceGetMatchingServices`（或对应 `IOServiceMatching`）到插件加载的完整顺序：`/System/Library/Extensions`、`.bundle`、`MetalPluginName`、`MetalPluginClassName` 在代码控制流中的先后与拼接关系（哪个先拼目录、哪个拼 `.bundle` 名）；`NSPrincipalClass` 是否被 Metal 驱动加载代码读取（还是只读 `MetalPluginClassName`）；
    - 初始化 selector 精确归属：`initWithAcceleratorPort:`（单参）与 `initWithAcceleratorPort:options:`（双参）分别由哪些类实现/调用（`_MTLDevice`、`MTLIOAccelDevice`、`IOGPUMetalDevice`、`MTLIOAccelServiceDescriptor`），插件设备类实例化后实际调用哪一个（指令地址 + `objc_msgSend` 前 `x1`/selector 引用解析证据）；如能解析 ObjC 元数据 superclass 链，给出建议基类与继承依据，不能完整解析就明确写出已证实部分与剩余 open item；
    - 给 B1 自研 `driver` 的结论清单：`Info.plist` 键建议（区分“有静态代码证据支持的键”与“通用 plist 惯例待真机验证的键”）、bundle 放置目录与命名规则、匹配的 IOKit service 名；entitlement/路径限制线索（精确 entitlement 键名字符串、`validPathPrefixes`/`validPluginSuffixes` 相关逻辑）与真机 AMFI/签名验证 open items（研究机 `AMFI` 放宽与否不臆断，写明未做真机验证）。
  - **问题②（Metal 4 复核）**：复核 `docs/gpu-pre-research.md` §5.3 的公共 Metal 4 类/协议 0 命中结论（同样 8 个名字字节计数即可），一句话确认 B1 `driver` 面向 iOS 18.7.8 Metal 3 代际，不引入 `MTL4*`。
  - **问题③（`MTLCompiler` 插件 ABI）**：
    - 用 dylib Mach-O 头扫描 + `LC_ID_DYLIB` 在共享缓存里找出**所有路径含 `MTLCompiler`** 的 dylib 映像，确认 `Versions/32023/MTLCompiler` 与 `Versions/32024/MTLCompiler` 是否**两份独立 Mach-O 都在共享缓存中**（给出各自 base VA、大小、导出符号差异），不能只看目录字符串；
    - 列出两份（若都存在）dylib 各自导出的 `_MTLCompiler*` 函数完整列表（名称 + VA + 所属版本目录）；明确 `_MTLCompilerCreate` 等 6 个名字分别属于哪一份或两者共有（上一卡只做了字节计数，未区分 32023/32024，本卡必须区分）；
    - 分析 `MTLCompilerService.xpc`（独立 Mach-O executable，66,672 B，位于镜像内 `raphael/System/Library/Frameworks/Metal.framework/XPCServices/MTLCompilerService.xpc/` 下）`dlopen` 32023/32024 的控制流：什么条件下选 32023、什么条件下选 32024（是固定顺序尝试 dlopen 失败回退，还是按请求版本/编译配置选？给指令地址与比较常量证据，不行就标 open）；
    - 反汇编 `MTLCompiler*` 各入口函数自身的 prologue/参数使用，并定位**系统侧 caller**（如 `MTLCompilerPluginInterface` 相关方法、`registerCompilerPlugin`、`compilerBuildRequest` 等符号附近对插件入口指针或 `dlsym` 结果的调用点，间接 `blr`/`blraa` 也可按上下文参数准备分析）与**若共享缓存中存在 Apple 自家导出 `_MTLCompilerCreate` 的编译插件 dylib**（用导出表/trie 或符号索引全量搜哪些 dylib 导出 `MTLCompilerCreate`——若有 Apple 自家插件，直接分析其 `MTLCompilerCreate` 函数体如何读取 `x0`/`x1` 参数内存布局是最强 ABI 证据！）；
    - 逐项对比 TurnipMetal `compiler/plugin.cpp` 的 4 个 C 入口签名（`MTLCompilerCreate(const void*, size_t)`、`MTLCompilerDelete(void*)`、`MTLCompilerBuildRequestWithSerializedBitcode(void*, const void*, size_t, uint32_t, const void*, size_t, const void**, const void**, size_t*)` 等——以 `/tmp/opencode` 或重新核验的上游源码真实签名为准并引用行号，**先自己读源码抄准原型，不要凭记忆写**）与 iOS 证据：参数个数与寄存器（`x0..x7`）、各参数宽度与语义线索、`CompileKey`/`keyBytes` 长度与结构偏移、输出参数个数与指针层级、返回类型（指针/整数/结构体 sret `x8` 隐式返回指针特征——特别检查 `MTLCompilerBuildRequestWithSerializedBitcode` 是否使用 `x8` 间接结果返回或写指针参数，这是结构体按值返回 vs 指针返回的关键判据！）、`MTLCompilerReleaseReply` 的实参个数（TurnipMetal 只传 1 个 `plugin` 参数并自己持有 `reply`，而很多 Apple C 接口的 ReleaseReply 会接收 `plugin + reply` 两个参数——**重点核验 iOS 的 `MTLCompilerReleaseReply` 到底用 `x0` 几个参数、是否读 `x1`**！这是预研报告未覆盖的高价值差异点）；
    - `bitcodeVersion`（`32023` = `0x7d17`，`32024` = `0x7d18`）与 `serviceFlags`/`openGLServiceFlags` 位线索：可在 `MTLCompiler` 两份 dylib 与系统 caller 中搜索 `movz` 立即数 `0x7d17`/`0x7d18` 或常量加载，给实测证据；查不到写 open；
    - 明确列出：**已可写进 C 头文件的契约项** vs **必须留待真机最小探针验证的 open items**（每条 open item 给具体最小探针思路，不实现探针、不触机）。
  - 末尾附：复现方法摘要（临时脚本逻辑说明 + 脱敏命令，完整可复现脚本放证据目录 `scripts/` 但不入 git 亦可；报告内引用指令时每处只列少量“VA: 助记符 操作数”关键行、**不写机器码 hex 字节列**、单段不超过 12 条指令，全报告引用指令总行数 ≤200 行，禁止贴完整函数体或大段 strings 转储）。
- 新建 `tests/gpu_ios18_spi_contract.json`：机器可读契约事实（只含非版权事实数据：dylib 路径、子缓存文件名、映射 `address/size/fileOffset` 十进制整数、函数/字符串 VA（十进制整数或 `0x` hex 字符串，全文件统一一种类型，推荐整数）、导出名/selector 名/IOKit 属性名字符串、布尔结论、`sha256` 字符串、问题①②③结论字段与 open item 字符串列表）。**严禁包含 Apple 指令字节数组、hex 机器码 blob、长段反汇编文本、完整 strings 列表或任何 Apple 二进制内容**。
- 新建 `tests/test_gpu_ios18_spi_contract.py`：纯 Python 标准库主机测试（不读 `artifacts/`、不需要私有镜像，Linux CI 直接可跑），对 `gpu_ios18_spi_contract.json` 做**语义与自洽校验**而不是只断言文件存在：
  - 校验每份 dylib 基址/大小合法且互不重叠（或重叠时说明并拒绝非法声明）；每个函数符号 VA 落在声明所属 dylib 的地址区间内，且落在声明子缓存的某个 `address <= VA < address+size` 映射内；每个 cited 指令 VA 同样满足映射归属且 `file_offset == fileOffset + (va - address)` 算术一致；
  - 问题①必须有基类候选与 selector 归属字段、问题② 8 个 MTL4 公共名计数全为 0、问题③ `32023`/`32024` dylib 记录非空且每个列出的 `_MTLCompiler*` 导出名非空字符串且属于声明 dylib 的导出集合；每个结论字段状态只能是 `confirmed-static` 或 `open-item`；`confirmed-static` 的结论必须携带非空证据引用（VA 或子缓存+映射+指令地址），`open-item` 必须带非空解锁条件说明；
  - 报告 `docs/gpu-metal-ios18-spi-forensics.md` 存在且包含问题①②③章节、未测/open items 段落、`MTLCompilerReleaseReply` 参数个数结论段，且不含 `/home/`、不含超长 hex 串（用正则检查连续 `[0-9a-fA-F]{32,}` 只允许白名单的 sha256/commit——用显式允许的哈希集合校验，任何非预期 64 位 hex 即失败，可抓出误贴的机器码）；
  - **至少 4 个变异负例测试**（在 `tempfile.TemporaryDirectory` 内深拷贝 JSON dict 篡改后写入临时 JSON 再跑校验函数/子进程，断言返回错误或测试非零退出）：例如 (a) 把某函数 VA 改到所属 dylib 区间外或映射外、(b) 把某结论改为 `confirmed-static` 但清空证据 VA 列表、(c) 往 `MTL4` 计数里改一个非零但报告仍声称 0/或把 MTL4 计数改非零、(d) 给 `open-item` 清空解锁条件 / 或破坏 `file_offset` 算术一致性。测试要调用同一个真实校验函数，保证上述篡改确实触发拒绝。

## 本机主控已实测验证的取证原语（可直接使用，避免重复踩坑）

以下全部为主控 2026-12-31 在本机真实跑通的结论，可直接写进你的取证脚本逻辑：

1. **镜像与内部路径**：
   - 主仓镜像绝对路径在 shell 环境变量或临时脚本中用（主仓路径 `/home/zengfan/文档/默认项目/k20pro/raphael-ios18/artifacts/rootfs/0.1.0/rootfs-base-0.1.0.img`——**此绝对路径只用于临时脚本 shell，绝不写进 git 跟踪文件**；git 文件写 `artifacts/rootfs/0.1.0/rootfs-base-0.1.0.img`）。worktree 不共享主仓 `artifacts/`。
   - HFS+ 内用户态 OS 缓存目录前缀：`raphael/private/preboot/Cryptexes/OS/System/Library/Caches/com.apple.dyld/`（**不要误用** `.../System/DriverKit/System/Library/dyld/` 下的 DriverKit 缓存）。
   - `MTLCompilerService` 完整路径：`raphael/System/Library/Frameworks/Metal.framework/XPCServices/MTLCompilerService.xpc/MTLCompilerService`。
2. **7z 提取怪癖与哈希兜底（已实测）**：
   - 命令 `7z e -so <img> '<完整内部路径>' > <tmpfile>` 提取 `.symbols` 时会写出**完整正确**的 `870563840` 字节文件（sha256 `f1077bf5cacd4a5f4c0df055f57853bf1d4e6314c23a49a06cc45aa71f180dd7`），但 7z 进程在末尾可能报 `Data Error` 并以非零码退出（HFS+ 兼容告警）。
   - **硬规则**：提取后必须校验 `size` 和 `sha256`（`.symbols` 用上述精确值；其它已记录哈希见 `docs/gpu-pre-research.md` §5.2；未预记录哈希的文件须先校验 size 非零/与 `7z l` 目录列出的未压缩大小一致，再把算出的 sha256 记入证据），哈希匹配才算提取成功，绝不裸忽略错误码。
   - 临时磁盘：`/tmp` 有约 150 GB 可用；所有提取到临时目录（`tempfile.mkdtemp(dir="/tmp/opencode")` 或自管 `/tmp/opencode/` 子目录），**任务结束前清理你创建的临时提取物**（尤其 GB 级缓存文件）。主机内存有限，解析大文件用 `mmap`（`ACCESS_READ`）而不是整块读进 Python `bytes` 切片。
3. **子缓存容器头与 VA→文件偏移映射（已实测）**：
   - `.01`、`.symbols` 等文件开头是 `dyld_cache_header`（前 16 字节 `"dyld_v1  arm64e\0"`），**不是** `0xfeedfacf` Mach-O！
   - header 偏移 16（u32）= `mappingOffset`，偏移 20（u32）= `mappingCount`；映射表项从 `mappingOffset` 开始，每项 32 字节 `<QQQII` = (`address`, `size`, `fileOffset`, `maxProt`, `initProt`)。
   - 某 VA 落在某子缓存某 mapping（`address <= VA < address+size`）时，其在该子缓存文件内的字节偏移 = `fileOffset + (VA - address)`。实测 `_getMetalPluginClassForService` VA `0x1826f7f84` 落在 `.01` 的 mapping（`address=0x180000000`=6442991616, `size`=87310336, `fileOffset`=0）内。
4. **`.symbols` local nlist 符号表（已实测）**：
   - `.symbols` header 偏移 72（u64）= `localSymbolsOffset`（实测 `16384`），偏移 80（u64）= `localSymbolsSize`（实测 `868830967`）。
   - `dyld_cache_local_symbols_info` 位于 `[localSymbolsOffset, localSymbolsOffset+localSymbolsSize)` 起点，前 24 字节为 `<6I`：`nlistOffset`（相对 local info 起点，实测 `61808`）、`nlistCount`（实测 `12079112`）、`stringsOffset`（相对 local info 起点，实测 `193327600`）、`stringsSize`（`675503367`）、`entriesOffset`（`24`）、`entriesCount`（`3861`）。验证关系 `nlistOffset + nlistCount*16 == stringsOffset`（实测精确成立）。
   - 每条 `nlist_64` 16 字节 `<IBBHQ`：(`n_strx`, `n_type`, `n_sect`, `n_desc`, `n_value`=符号 VA)；字符串在 `local_info_start + stringsOffset + n_strx` 处 C 字符串。用 `mmap` 顺序遍历约 1200 万条约数秒即可完成。`entries` 表（`entriesCount` 项，每项含 dylib 偏移与起始 nlist 索引范围）可辅助把符号归属到具体 dylib。
   - 注意：`_getMetalPluginClassForService` 在 local nlist 找到了；但部分 `_MTLCompiler*` 导出符号不在这份 local nlist 字符串里（主控检索 `_getMetalPluginClassForService` 命中 1 个，而 `_MTLCompilerCreate` 未在该 nlist 命中，与预研报告“`_MTLCompiler*` 在 `.dyldlinkedit`/`.58` 匹配”一致）——所以 **`_MTLCompiler*` 导出表必须走各 dylib 的 export trie 解析**，不能只靠 local nlist。
5. **在子缓存里定位 dylib Mach-O 头与 export trie（推荐做法，纯 stdlib 可实现）**：
   - 子缓存内的 dylib 映像头按页（通常 `0x1000`）对齐放在可执行映射中。用 `mmap` 只读映射子缓存文件（先按文件大小 map），在可执行 mapping 对应的文件区间用 `mm.find(b"\xcf\xfa\xed\xfe", pos)`（`0xfeedfacf` 小端字节）搜索，并过滤偏移页对齐（或段对齐）且 `header` 的 `cputype == 0x0100000c` 候选；解析 `load_commands` 找 `LC_ID_DYLIB`（`cmd == 0xd`，名字字符串偏移在 `cmd+8` 的 `lc_str`）取得 dylib 安装路径（如 `/System/Library/PrivateFrameworks/MTLCompiler.framework/Versions/32023/MTLCompiler`）。这样得到每个 dylib 的 `mach_header_va` 与所在子缓存文件，**比按文件名猜 `.NN` 可靠**。
   - 解析每个 dylib 的导出符号：遍历其 `LC_SEGMENT_64`（`cmd=0x19`）和 `LC_DYLD_EXPORTS_TRIE`（`cmd=0x33`：`dataoff` 在 `cmd+8` u32、`datasize` 在 `cmd+12` u32，`linkedit_data_command`）或 `LC_DYLD_INFO_ONLY`（`cmd=0x80000022`：`export_off` 在 `cmd+40` u32、`export_size` 在 `cmd+44` u32；`LC_DYLD_INFO` 字段顺序为 rebase/bind/weak/lazy/export 各 off+size 共 5 对，第 5 对 export 在 `cmd+40`）。把 `export_off` 对应到缓存文件位置时验证它属于哪个 mapping 或用 dylib 内 linkedit 段换算（**务必用抽样验证**：解析出的每个导出 VA 应落在 `__TEXT` 映射内且字节非全零，抽取前几个用下述 `llvm-objdump` 反汇编确认是合理 prologue/函数体，若大量 VA 落在非代码区说明 `dataoff` 映射换算错了，先修正再采信）。
   - ULEB128 export trie 节点格式（Apple `mach-o` 标准）：节点 = `terminalSize` ULEB →（若 `terminalSize>0`：`flags` ULEB；若 `flags & 0x08`（REEXPORT）则 `ordinal` ULEB，否则若 `flags & 0x10`（STUB_AND_RESOLVER）则两个 ULEB，否则 `address` ULEB）→ 跳至 `nodeStart + terminalSize` 后为子节点序列（`label` C 字符串 + `childNodeOffset` ULEB，偏移相对 trie 起点）。根节点在 trie 起点，深度优先遍历拼路径名即得 `(导出名, VA=dylibImageBase + address, flags)`（注意 trie 中 `address` 是相对 `mach_header` 映像基址的偏移——用已知符号如某已知导出名验证 `VA` 落在该 dylib `__TEXT` 内且反汇编合理）。若 trie 解析遇到困难，允许先用字节/字符串交叉引用定位导出项，但结论要如实标证据等级。
6. **反汇编方法（已实测，`llvm-objdump-18` 必须这样调用）**：
   - 本机 `llvm-objdump-18` **不支持 `-b binary`**（报 `unknown argument '-b'`）；直接切片裸 bytes 它也不反汇编。
   - 已实测成功的包装法：从子缓存取出待反汇编字节 `code`（长 `L` 字节），在临时目录写文件：
     - `mach_header_64` 32 字节：`<8I` = `(0xfeedfacf, 0x0100000c, 0x80000002, 1, 1, 152, 0, 0)`；
     - `segment_command_64` 72 字节：`<II16sQQQQiiII` = `(0x19, 152, b"__TEXT"+b"\0"*9, start_va, L, 0x1000, L, 5, 5, 1, 0)`；
     - `section_64` 80 字节：`<16s16sQQ8I` = `(b"__text"+b"\0"*10, b"__TEXT"+b"\0"*9, start_va, L, 0x1000, 2, 0, 0, 0x80000400, 0, 0, 0)`（`flags=0x80000400` = `S_ATTR_PURE_INSTRUCTIONS|S_ATTR_SOME_INSTRUCTIONS`，`flags=0x80000000|0x400` 若 `llvm` 提示改 `0x80000000` 或普通 text flags 实测均可；主控实测用 `0x80000400` 成功反汇编出 `pacibsp`！）；
     - 三段拼接后右侧补 `0` 到长度 `0x1000`，再追加 `code` 字节。
   - 运行 `llvm-objdump-18 -d --arch=arm64 <slice.macho>`，输出地址列就是真实 VA，且正确显示 `pacibsp` 等 arm64e 指令（对比：Python `capstone 4.0.2` 虽能跑，但把 `pacibsp` 显示为 `hint #0x1b`，所以**反汇编以 `llvm-objdump-18` 为准**，Python 适合批量算 `bl`/`adrp` 目标地址）。
   - `bl` 立即数解码（批量找 xref 超快）：若 `(insn & 0xfc000000) == 0x94000000`，`imm26 = insn & 0x03ffffff`，若 `imm26 & (1<<25)` 则 `imm26 -= (1<<26)`，`target_va = insn_va + (imm26 << 2)`；`b` 同理但掩码不同（只扫 `bl` 即可找函数调用点）。`adrp` + `add` 配对计算字符串/selector 地址时注意 `adrp` 的 imm 是 21 位符号扩展后左移 12 位加到 `(pc & ~0xfff)`。
   - 对 `bl` 跳到 stub 的情况：stub 内通常是 `adrp x16, ...` + `ldr x16, [x16, #off]`（或 auth 版 `ldraa`/`autia`）+ `br`/`braa`。GOT/符号指针槽里的 8 字节可能含 PAC/chained 编码；若原始值低位映射到已知代码 VA（在已知段范围内）则直接定位目标符号，否则如实记录槽 VA 与原始值哈希/低 32 位候选并标 `open-item`，不编造目标函数名。
7. **仓库门禁陷阱（已核对 `tools/check` 与测试）**：
   - `tools/check` 通过 `git ls-files` 扫描文本：新文件**必须先 `git add`** 再跑 `./tools/check` 才会被静态规则扫到；
   - `CODE_DIRS`（含 `tests/`）与多数源码目录文本禁止出现 `/home/`、`/Users/` 绝对路径、旧仓名（`UniXNU-raphael-iOS18-K20Pro`、`UniXNU-raphael-next`）、硬编码 sudo 口令、私钥串；禁入库 `.ipsw/.img/.bin/.mbn/.mdt/.tgz/.zip/.pem/.key` 等后缀文件；`.json` 中也不要写 `/home/`。
   - `./tools/check` 会自动发现并计入 `tests/test_*.py`（测试总数对账自动加，不用改计数测试）；`tests/test_tasks_board.py` 会校验卡片数与状态——**你不要改任何任务卡或 `tests/test_tasks_board.py`**，本卡保持 `doing` 由主控在合并后改 `done`。

## 非目标 / 红线

- 不接触手机、不调用 `tools/device`、不运行 `fastboot`/`adb`、不打开串口、不动摄像头；不声称任何真机运行或 Gate 结论。
- 不修改 `docs/gpu-pre-research.md`、ADR、`pins/`、`boards/`、`drivers/`、`kernel/`、`tools/`、`userland/`、`runtime/`、`image/`、`.github/`、任何既有 `tests/` 文件、任何任务卡或 `docs/TASKS.md` / `docs/STATUS.md` / `docs/SUBSYSTEMS.md`。只新建白名单的 3 个文件。
- 不运行/加载提取出的 Apple 可执行文件（绝不 `exec`/`dlopen` 它们，只做 `mmap`/字节读取/离线反汇编）；不挂载 503 GB HFS+ 镜像到系统盘、不构建新 rootfs、不修改镜像与 IPSW。
- 证据目录（工作区 `调试记录/<YYYY-MM-DD>-gpu-metal-spi/`，不入 git）可以保存完整脱敏日志、临时脚本副本（可复现性用）、指令反汇编文本（本地证据属于本机调试记录，但仍遵守不入 git、不外传 Apple 二进制原则）；若写 `evidence.json` 须通过 `python3 tools/evidence --check --evidence-dir /home/zengfan/文档/默认项目/k20pro/调试记录`（shell 临时执行用绝对路径无妨，git 文件里别写该绝对路径）。
- 本任务为纯静态取证：即使全部 3 个问题都拿到静态证据，也不等于运行时加载或真机验证通过，不得宣称 M3 Gate 或 GPU 驱动可用。

## 验收

- [x] `git status --porcelain` 干净且所有改动已本地提交；`git diff --name-only main...HEAD` **恰好只含 3 个新文件**：`docs/gpu-metal-ios18-spi-forensics.md`、`tests/gpu_ios18_spi_contract.json`、`tests/test_gpu_ios18_spi_contract.py`。
- [x] 报告逐项回答问题①②③（含 `getMetalPluginClassForService` 调用链、属性读取、bundle 路径拼接、初始化 selector 归属、`MTLCompiler` `32023` vs `32024` 两份 dylib 是否在缓存及各自导出表、服务侧 dlopen 选择逻辑、4+2 个 `_MTLCompiler*` 入口参数/`x8` sret/`MTLCompilerReleaseReply` 实参个数与 TurnipMetal `plugin.cpp` 的逐项对照表——每项注明 `confirmed-static` 或 `open-item` 与证据地址/出处；TurnipMetal `plugin.cpp` 原型须引用真实源码行号）。临时提取目录已清理（报告中记录清理确认）。
- [x] `python3 -m unittest -v tests.test_gpu_ios18_spi_contract` 通过，≥4 个变异负例均确认被校验函数拒绝（报告中列出每个负例改了哪个字段、期望错误类型/断言）。
- [x] 新文件 `git add` 后 `./tools/check` 全绿；`python3 tools/tasks validate` 通过；未修改任何既有文件（`git diff --stat main...HEAD` 中无 `M` 状态行）。
- [x] 证据归档到工作区 `调试记录/<YYYY-MM-DD>-gpu-metal-spi/`（`README.md`、`结论.md`、脱敏 `commands.txt`、本地脚本副本、关键函数/调用点反汇编证据日志、JSON 测试日志；`evidence.json` 可选但写了就必须通过 evidence check）。不自行 push（除非主控派发指令另述，本卡未授权 push），不合并 `main`。

## 固定返回报告格式

```text
任务：T-M3-PRE-02
结果：完成 / 阻塞 / 失败
提交：<commit sha>
验证：<./tools/check、单测、mutation/变异负例结果；临时目录已清理证明>
证据/产物：<3 个入库文件路径、工作区证据目录路径、关键 confirmed-static 结论摘要>
未测/遗留：<哪些 ABI 项仍为 open-item、需要何种真机探针或进一步分析>
```
