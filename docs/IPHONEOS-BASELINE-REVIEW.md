# iPhoneOS 基线复核与 M1 直通链收缩

> 日期：2026-12-31
> 范围：pinned `xnu-11215.81.4`（`d4514f0bc1d3f944c22d92e68b646ac3fb40d452`）的
> `MASTER.arm64.iPhoneOS` / `MASTER.arm64.MacOSX` / `MASTER.arm64.raphael` 对照，
> 以及 M1 设备链 `boot/device → boot/darwin → XNU` 直通化。
> 本轮为纯主机侧复核/实现；未接触手机、未改 XNU 补丁、未写闪存。

## 1. 结论

1. **M1 继续使用 `PLATFORM=MacOSX` / `XNU_TARGET_OS_OSX`，不把 XNU build
   platform 切到 `iPhoneOS`。** 当前 `darwin-xnu-build` 固定用 macOS SDK
   （`SDKROOT=macosx`），切 iPhoneOS 会同时改变链接基址/`ARM_LARGE_MEMORY`/
   内存布局/内核 ABI 和所需 SDK/KDK，超出可复现 CI 与当前 boot_args/ADT
   契约，且没有证据表明 M1 bring-up 需要该切换。
2. **不在 `MASTER.arm64.raphael` 上直接加 `config_embedded`。**
   `config_embedded` 在当前 `PLATFORM=MacOSX` 下会启用 syscall 表里的
   `pid_hibernate`，但该函数在 pinned XNU 中仅在 `!XNU_TARGET_OS_OSX`
   下编译；即使编译通过也存在不可达 ABI 语义；因此保持现有 MacOSX 选项集，
   等出现明确 iOS 用户态 ABI 证据并统一处理 platform 语义时单独立项。
3. **保留 `MASTER.arm64.raphael` 的现有派生关系**：以 MacOSX 为基线，额外
   只有 `nos_arm_asm`/`nos_arm_pmap`、空的 `CPU_COUNTERS_BASE`/`PARAVIRT_BASE`
   与 `raphael_hfs`（由 `core/0002` 加入 `MASTER.arm64.MacOSX` 的 FILESYS_BASE；
   `.raphael` 注释与 `MASTER.arm64.MacOSX` 保持同步）。没有新的配置选项进入
   XNU 补丁，因此不需要重编内核/重跑 kernel CI 来验证本次复核。
4. **M1 设备直通链已收缩为 `boot/device → boot/darwin → XNU`**：设备链不再
   编译/链接 UEFI runtime、FAT 或 `boot/menu`，不再生成/读取
   `menu_config.h`；stage0 内嵌的一次性 `PROFILE` 请求直接交给
   `boot/darwin` 的固定 profile API (`raphael_darwin_prepare_fixed` /
   `raphael_darwin_xnu_prepare_fixed`)，`NONE`/未知 profile 失败关闭，无
   default/fallback。`boot/uefi`/`boot/menu` 模块及其 host tests 保留作
   未来交互式菜单/存储后端的独立组件，不在当前关键路径。

## 2. 源码证据：为什么不能直接切 `PLATFORM=iPhoneOS`

pinned 树：`kernel/worktree/tm205-xnu`（`xnu-11215.81.4` +
`darwin-xnu-build` pin `663906528d1cd5ea8fde7de6f16de73db9511549`）。

| 事实 | 证据 |
| --- | --- |
| build.sh 固定以 macOS SDK 构建 | `research/xnu/darwin-xnu-build/build.sh:552,584,712,732,780` 全部传 `SDKROOT=macosx`；`make install ... TARGET_CONFIGS="$KERNEL_CONFIG $ARCH_CONFIG $MACHINE_CONFIG"`；没有 iPhoneOS SDK/KDK 输入路径 |
| `PLATFORM` 来自 SDK | `makedefs/MakeInc.cmd:148-152` 由 `xcrun -sdk $(SDKROOT) -show-sdk-platform-path` 推导 `PLATFORM`；`MACOSX` SDK 对应 `MacOSX` |
| 目标宏按 platform 切换 | `makedefs/MakeInc.def:93-94` `PLATFORM=MacOSX` → `-mmacosx-version-min=... -DXNU_TARGET_OS_OSX`；`:110-111` embedded platform → `-miphoneos-version-min=... -DXNU_TARGET_OS_IOS` |
| 链接基址/大内存模型按 platform 切换 | `makedefs/MakeInc.def:356-366`：非 MacOSX 为 `ARM64_LINK_ADDR=0xfffffff007004000`、`-UARM_LARGE_MEMORY`；MacOSX 为 `ARM64_PLKSEG_ADDR=0xfffffe0004004000`、`ARM64_LINK_ADDR=0xfffffe0007004000`、`-DARM_LARGE_MEMORY=1` |
| 当前布局/契约依赖 MacOSX 分支 | `boot/device/layout.py`/`README.md` 的 `xnu_virt_base=0xfffffe0006000000`、`top_of_kernel_data`、16 KiB 页和 32 MiB L2 block 偏移都按 MacOSX 链接布局/当前 kernel artifact 固定；`config/MASTER.arm64.raphael` 的 `KERNEL_BASE` 也以 MacOSX 为基线 |
| iPhoneOS 与 RAPHAEL/MacOSX 选项差异大 | `config/MASTER.arm64.iPhoneOS:19-56,75-96` vs `config/MASTER.arm64.MacOSX:19-54,70-91`：iPhoneOS 有 `xsmall`/`msgb_small`、`config_embedded`、`config_enforce_signed_code`、`config_code_signature_reconstitution`、`config_imageboot_img4`、`rosetta`、`vps_dynamic_prio`/`jetsam`/`freeze`/`phantom_cache`/`config_secluded_memory`/`config_cs_validation_bitmap`/`config_map_ranges`；没有 `raphael_hfs`（新仓 HFS root 必需）与 MacOSX 的 `config_netboot`/`config_ext_resolver`/`coredump` 等 |
| 源码语义差异 | pinned XNU 中 `XNU_TARGET_OS_OSX` 源码引用 809 处、`XNU_TARGET_OS_IOS` 39 处；关键例：`bsd/kern/bsd_init.c:993-1015`（arm64 MacOSX imageboot rootauth 分支）、`bsd/kern/kern_codesigning.c:1037-1050`（OSX 未签名代码特例）、`bsd/kern/kern_exec.c:1428-1434,7728-7767`（IOS platform/alien map/third-party-platform 检查）、`osfmk/kern/startup.c:440-444`（max_mem）、`pexpert/arm/pe_init.c:293-305`（progress boot-arg 分支）、`bsd/dev/arm/kern_machdep.c:43-51` |

## 3. 为什么不启用 `config_embedded` / `config_imageboot_img4` 等 iPhoneOS 选项

| 选项 | pinned 证据 | 结论 |
| --- | --- | --- |
| `config_embedded` | `bsd/kern/syscalls.master:434-438`：`CONFIG_EMBEDDED` 时 syscall 435 为 `pid_hibernate`；`bsd/kern/kern_proc.c:6206-6214`：`pid_hibernate` 定义整体位于 `#if !XNU_TARGET_OS_OSX`；`CONFIG_EMBEDDED` 仅另有 `libkern/c++/OSKext.cpp:4531-4546`（removeKext 仅 DriverKit dext）与 `osfmk/corecrypto/cc_debug.h:51`（printf extern 保护）少量使用 | 当前 `PLATFORM=MacOSX` 下打开会得到 syscall 表引用但无实现（或运行期不可用）的 ABI 不一致；不启用。OSKext/cc_debug 的差异与 M1 启动无关 |
| `config_enforce_signed_code` / `config_code_signature_reconstitution` | 在 pinned `config/MASTER` 中没有对应 `options CONFIG_ENFORCE_SIGNED_CODE`/`CONFIG_CODE_SIGNATURE_RECONSTITUTION` 行（仅 iPhoneOS 配置注释列名）；源码 `bsd/kern/mach_loader.c:522,1509`、`bsd/kern/kern_cs.c:94,920,939,957`、`bsd/kern/ubc_subr.c:4654` 引用 | 在当前开源树中并非可用的配置开关；强行定义还会与本研究设备“无 SEP/AMFI 放宽”的安全边界冲突，不启用不臆造 |
| `config_imageboot_img4` | `bsd/kern/imageboot.c:53-56,126-128,771-861,1132-1146` 引入 `libkern/img4/interface.h`/`img4/firmware.h`、apticket 与 Image4 manifest 认证；源码/头文件存在，但 M1 root 由 HFS+ userdata 直接挂载，不走 DMG/imageboot | M1 不需要；引入会扩大认证/私有库依赖，留待需要 imageboot 的独立任务 |
| `xsmall` / `msgb_small` | `config/MASTER.arm64.iPhoneOS:19`；`config/MASTER:190-303,657-667` 会缩小 VNODE/AIO/网络/IPC/消息缓冲等资源 | 与 M1 bring-up 无关，且会改变 3GB/6GB 内存设备行为；保持 MacOSX 的 `medium`/`msgb_large` 与 16K 页配置 |
| `config_ext_resolver` | `config/MASTER.arm64.MacOSX:27`/`.raphael:40` 保留；`bsd/kern/syscalls.master:292-293,440` 与 `kauth` resolver 相关；新仓 `core/0006`/`docs/STATUS` 已记录旧仓 0302 的相关问题 | 保留 MacOSX 选项兼容 macOS resolver；Sweet iOS 无 `memberd` 时的 `kauth` 阻塞问题已在当前仓 `core/0003`/后续 identity 路径核对（见 pre-mortem）而不是靠切 platform 解决 |

## 4. 保留 `XNU_TARGET_OS_OSX` 的已知语义偏差（需后续逐项复核）

这些不是 M1 boot 阻断，但属于“MacOSX 基线跑 iOS 用户态”的已知风险，登记到
`docs/PRE-MORTEM.md`，以后遇到具体崩溃/断言时以最小补丁处理，不要用全局
`PLATFORM` 翻转掩盖：

- `bsd/kern/bsd_init.c:993-1015`：arm64 MacOSX + `CONFIG_IMAGEBOOT` 下
  `require_rootauth = !imageboot_desired()`（默认 true）；当前 `core/0003`/
  `core/0005` 对未封装 HFS root 显式跳过 `IOSecureBSDRoot` 并把
  `FSIOC_KERNEL_ROOTAUTH` 失败降级为日志，属于研究设备接受的行为差异。
- `bsd/kern/kern_codesigning.c:1037-1050`：OSX 未签名代码路径放宽；当前
  AMFI/平台安全本身为研究放宽，M1 不依赖此分支，M2 用户态签名验证需真机复核。
- `bsd/kern/kern_exec.c:7728-7767`、`bsd/kern/kern_proc.c:2991-3010`：
  iOS 专属 platform binary / driver-debug 规则不生效；M2 launchd/Safari
  等用户态若触发相关检查需按具体路径补丁。
- `bsd/kern/kern_exec.c:1428-1434`、`bsd/kern/mach_loader.c:1411-1445`：
  `PLATFORM_IOS` 二进制会被标记 alien map；OSX 分支已按此处理；但
  `XNU_TARGET_OS_OSX` 的 ptrauth preview/3P plugin 分支与当前 zero-PAC
  内核不同，M2 arm64e 用户态执行需实测。
- `osfmk/kern/startup.c:440-444`、`pexpert/arm/pe_init.c:293-305`：仅
  `max_mem` 与 progress boot-arg 显示差异，无布局/功能风险。

## 5. M1 直通链收缩实现摘要

- **请求唯一来源**：`boot/integrate.py --target device` 生成的 stage0
  payload 仍要求 `request_kind=PROFILE` 且 `request_profile == manifest.profile`
  （已由现有 validation 保证）；`boot/device` stage1 不再有 menu config 或
  fallback selection。
- **`boot/darwin` 固定 profile API**：新增
  `raphael_darwin_fixed_request_t`（`boot_config`/`request`/`memory_map`/`adt`/
  `kernel_entry`/`bootargs_buffer`/`bootargs_capacity`，64 B ABI 静态断言）、
  `raphael_darwin_prepare_fixed()` 与
  `raphael_darwin_xnu_prepare_fixed()`。固定路径直接按 `request->profile`
  在 `boot_config->profiles[]` 查找精确匹配：`NONE` → `EMPTY_CONFIG`，未知
  → `UNKNOWN_PROFILE`，非法 kind/空 profile → `INVALID_ARGUMENT`，版本不匹配
  → `BAD_VERSION`；无 default/fallback。旧的 `raphael_darwin_prepare()`/
  `raphael_darwin_xnu_prepare()` 保留给 host/E2E 的 `boot/menu` 兼容测试。
- **device 计划/状态收缩**：`raphael_device_stage1_state_t` 只剩
  `xnu_prepared` + `bootargs_buffer`（2192 B，`boot_args` 仍在 offset 0）；
  stage1 去掉 `uefi_runtime_init()`/`boot_menu_select()` 调用及
  runtime/selection 存储；保留原 UEFI memory map 的页面基址/大小对齐校验
  （移入 `device_validate_memory_map_alignment()`，失败归 DARWIN step），
  结构与重叠校验由 `boot/darwin` 承担；步骤枚举收缩为
  `VALIDATE/DARWIN/MAPPING`，early-stage failure reason 同步删除 RUNTIME/MENU。
- **构建/清单**：`boot/device/build.py` 不再加载 `boot/menu/config.py`、不生成
  `menu_config.h`、不编译 `boot/menu/src/boot_menu.c` 或任何 `boot/uefi` 源码；
  链接出的 chain ELF 断言无 `boot_menu_select`/`uefi_runtime_init`/
  `uefi_memory_map_build` 符号。`boot/integrate.py --target device` 的
  `DEVICE_COMPONENTS` 收缩为 `boot_chain` + `darwin_config`，manifest/layout
  config 只记录 `darwin_config_sha256`；不再依赖 `boot/menu/menu.toml`。
- **保留模块边界**：`boot/menu/`、`boot/uefi/` 及其 host tests 仍独立存在，
  作为未来菜单/存储后端的可移植模块；当前 `boot/device` 设备链不链接它们。
- **重试镜像**：使用相同 T-M1-35 kernel / CPU-facts ADT / FDT 重建的
  device daily 镜像新路径与哈希记录在 `docs/STATUS.md` 与
  `../调试记录/2026-12-31-tm1-16-layout-l2-align/`（保留旧 layout 镜像作
  对照；新镜像待用户将手机恢复 fastboot 后做单次 RAM-only 验证）。
