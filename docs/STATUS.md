# 当前状态

> 更新时间：2026-12-28
> 阶段：**M1 引导与内核地基（T-M1-01～T-M1-06 已验收，T-M1-07 执行中）**
> 任务队列与任务卡见 [`docs/TASKS.md`](TASKS.md)；M0 全部任务已验收（`T-M0-01`~`T-M0-10`），M1 任务已拆分。

## 已完成

- 建立全新干净仓库 `raphael-ios18/`（不依赖旧仓代码/补丁/rootfs 产物）。
- 架构方案：`docs/ARCHITECTURE.md`。
- 开发入口：`AGENTS.md`。
- 许可证：BSD-2-Clause-Patent（`LICENSE`）；初始基线已提交并推送至私有远端 `origin/main`。
- `docs/SUBSYSTEMS.md` 初始子系统表。
- `tools/check` 基线门禁 + `tests/test_check.py`：禁止旧仓引用进入代码/配置、禁止 `stage-*.sh`、禁止诊断/临时 boot-arg 进入 `daily`、禁止私钥/硬编码口令、禁止私有输入/产物/固件与 lock 文件入库、TOML/JSON 语法检查。
- `tools/inputs` 私有输入校验器 + `tests/test_inputs.py`：按本机 `boards/raphael/firmware.lock.toml`（gitignored）校验固件/Apple 输入/备份 manifest。
- 私有输入已准备并校验（全部在 `inputs/`，gitignored）：
  - iOS 18.7.8 iPhone11,8 (22H352) IPSW：8,683,785,175 B，SHA256 `aa6426a4…` 校验通过；
  - D22AP 模板（iPhone10,3 16.7.16 20H392 的 `DeviceTree.d22ap.im4p`）：ZIP CRC32 + IM4P/lzfse 校验，`base-d22ap.adt` 186,084 B SHA256 `9e670987…`；
  - 固件 61 个文件（wifi 39 / bt 2 / adsp 15 / gpu 5）全部 SHA256 校验通过；
  - 关键分区备份 `MANIFEST.sha256` 52/52 通过；官方线刷包 SHA256+MD5 通过；原 GPT 备份哈希已记录；
  - 本机私有 lock：`boards/raphael/firmware.lock.toml`、`boards/raphael/device.lock.toml`（均 gitignored）。
- 关键架构决策已定并写入 `docs/adr/`（ADR-0001~0008）：
  - 引导链全部自研重写（stage0/UEFI/菜单/DarwinLoader/DarwinBoot，不复用上游 Aloha/UniXNU/DarwinBoot）；
  - GPU 用户态自研 TurnipMetal 式（内核驱动 + driver/backend/compiler 分层）；
  - Wi-Fi 后端采用 mainline mac80211/cfg80211 + wpa_supplicant；
  - 外部驱动模块 + 最小树内补丁模型（M0 spike 验证链接 hook）；rootfs 一次性 VM/容器构建；BSD-2-Clause-Patent；main + 特性分支；私有输入 gitignored。
- 主机与 CI 环境已就绪（详见 `docs/HOST-SETUP.md`）：
  - `tools/preflight` 全绿：Python 3.12、clang、ldid `v2.1.5-procursus8`（`~/.local/bin/ldid`）、mtools、`mkfs/fsck.hfsplus`、lzfse、zstd、unzip、QEMU 8.2.2、Docker 29.1.3、`/dev/kvm` 读写可用、磁盘余量约 349 GiB；
  - GitHub Actions：`host.yml` 已通过；`macos-15-intel` 探测通过（macOS 15.8.3 / Xcode 16.4 / Apple clang 17.0.0 / 15 GiB RAM / 104 GiB avail）；
  - rootfs 构建策略：一次性 Linux VM/容器（不依赖宿主 sudo loop mount）。
- 文档口径同步与 `VERSION`（`0.1.0`，T-M0-01，验收 commit `a3bebb4`）：按 ADR-0003/0004/0005 修正 STATUS/SUBSYSTEMS/AGENTS/ARCHITECTURE/README 中与自研引导链、自研 TurnipMetal 式 GPU、mainline mac80211 + wpa_supplicant Wi-Fi 冲突的表述；`AGENTS.md`/`README.md`/`docs/STATUS.md` 均指向 [`docs/TASKS.md`](TASKS.md)。
- 源锁定 `pins/*.toml`（T-M0-02，验收 commit `c3be5b4`）：新增 `pins/{xnu,boot,linux-reference,wifi,gpu-userland,tooling}.toml`，锁定 XNU `xnu-11215.81.4`（annotated tag/deref commit）、darwin-xnu-build、macOS runner 记录、自研引导链参考规范/Apple D22AP 输入声明、Linux/raphael DTS 参考、mainline cfg80211/mac80211 + wpa_supplicant 2.11、Mesa 24.3.0/LLVM 19.1.0、ldid `v2.1.5-procursus8` 与 Python 依赖/主机工具基线；新增 `tests/test_pins.py` 校验 pin 完整性、格式与私有路径泄漏。
- `boards/raphael/board.toml` 核心 schema（T-M0-03，验收 commit `f85929a`）：`schema_version = 1`，覆盖 `project`（name/device/soc）、`adt`（D22AP 逻辑模板引用与模型/兼容/产品名/crypto-hash 等身份字段）、`memory`（bootloader 上报物理 RAM、XNU owned window 基线）、`storage`（UFS、`boot`/`userdata` 分区、LBA/大小/HFS+ 根卷）；每个关键数字带 `sources` 引用（`linux:` 固定 pin 路径+行号、`apple:` 模板逻辑属性、`spec:` 仓库规范、`evidence:` 工作区证据）；`tools/check` 扩展校验 section/`schema_version`/类型/来源格式/存储几何自洽/私有值泄漏，新增 `tests/test_board.py` 覆盖缺 section、缺来源、坏来源、非法类型、几何不一致、私有 MAC/路径泄漏等失败用例；取证记录 `调试记录/2026-12-28-board-toml/`。
- `boards/raphael/board.toml` 外设最小事实与来源（T-M0-04，验收 commit `5f93f77`）：新增 `display`（Visionox R66456 F11 1080×2340 AMOLED 命令模式面板/DSI/DCS 0x51、0x11、0x29、0x28、0x10 与 vddio/vcie/复位/TE 来源）、`touch`（GT9886/`goodix,gt9889`/qupv3_se19 I2C 0x5d/GPIO 54/122/98/100/配置与固件文件名来源）、`power`（PM8150 PON/RTC、PM8150B SMB5 充电/USB ICL 2.8A/USB_IN ADC、FG gen4 来源）、`keys`（KPDPWR 电源键、PM8150 GPIO6 音量上、RESIN 音量下）、`usb`（DWC3 0xa600000 high-speed、CDC-ECM）、`wifi`（WCN3990 SNOC/基址/`wlan_mem`/时钟/驱动供电名）、`bluetooth`（WCN3990 UART `qupv3_se12_2uart`/H4BC/PM8150 LDO 供电）最小字段；每个字段附固定 commit `linux:` 或仓库 `spec:` 来源。`pins/linux-reference.toml` 同步登记经核验的 7 个 raphael-dts 新路径与 mainline `hci_qca.c`；`tools/check` 扩展 board schema 校验，`tests/test_board.py` 新增外设 section 缺失/缺来源/类型/格式/地址范围失败用例。取证记录 `调试记录/2026-12-28-board-peripherals/`。
- `tools/xnu-tree` sync/verify/export 原型（T-M0-05，验收 commit `ba12ecf`）：新增可执行 `tools/xnu-tree`（Python，SPDX BSD-2-Clause-Patent）：`sync <dir>` 按 `pins/xnu.toml` 固定 commit 经 gitignored 本地缓存 `research/xnu/` 检出 XNU 树并把 `darwin-xnu-build` 固定 commit 检出到缓存目录，建立 `work` 分支与 `refs/xnu-tree/{baseline,applied}`、`.git/xnu-tree/state.json`，再按 `kernel/patches/<version>/series` 逐补丁 `git am --no-3way` 提交（失败立即 abort/reset 回 pin，无 fuzz/skip/强制行号）；`export <dir>` 从 `area: summary` 提交主题按 area 生成确定性 `NNNN-*.patch` + `.patch.license`（APSL-2.0）+ `series` 并清理陈旧导出文件；`verify <dir>` 校验导出字节/陈旧文件并从 pin 在临时目录重建比对树哈希；新增 `kernel/patches/README.md` 与 `kernel/patches/xnu-11215.81.4/{series,core/.gitkeep,link/.gitkeep}` 空系列骨架；新增 `tests/test_xnu_tree.py`（12 项，本地临时 Git fixture、不访问外网）覆盖同步基线、导出/重建 roundtrip 与跨树确定性、重复导出字节一致、补丁应用失败中止回滚、缺 license 拒绝、verify 篡改/陈旧/unexported/脏树失败、缺失/畸形 pin 报错与 CLI 成功路径。原型仅检出 dxb 固定 commit，尚未应用 dxb 基线补丁或执行 `kernel/setup/` hook（T-M0-08 及后续）。
- `tools/fetch-inputs`（T-M0-06，验收 commit `ca37de0`）：新增可执行 `tools/fetch-inputs`（Python，缓存目录 gitignored `research/inputs/`）：读取 `pins/*.toml` 的 git 源 pin（XNU/darwin-xnu-build/Linux/raphael DTS/Wi-Fi/GPU/ldid）与带 sha256 的 release/Python sdist archive pin；默认 `--check` 不触网校验本地缓存，`--fetch` 拉取缺失/不匹配项（git 固定 commit、archive sha256/size），`--json` 输出机器可读结果；一次列出缺文件/坏 TOML/缺字段/缺失/不匹配/错误，不处理也不打印 `inputs/` 私有输入或密钥；新增 `tests/test_fetch_inputs.py`（8 项，本地 file:// git/archive fixture，不访问外网）覆盖全缺失、fetch 后通过、损坏 archive、缺失 git commit、坏 sha、畸形 pin 多错并报、缺 pin 文件/坏 TOML 同报、错误 commit 失败与 check 模式不触网。
- `tools/build` preflight + runtime 最小骨架（T-M0-07，验收 commit `fa918c7`）：新增可执行 `tools/build`（`preflight` 汇总 host/private inputs/pins 配置/输出路径与磁盘检查，一次列全并返回非零；`runtime` 调用 `runtime/build.py`）；新增 `runtime/overlay.toml`（schema_version=1 空清单）与 `runtime/build.py`（校验 overlay v1、支持 `file-replace`/`symlink` 最小条目、路径穿越/重复 id/未知或未实现 kind 拒绝、确定性 `manifest.json` + `payload/` + `runtime.tar` 固定 mtime/uid/gid/排序，不实现设备 install/verify/rollback）；`.github/workflows/host.yml` 增加 `tools/build runtime` 步骤；新增 `tests/test_build.py`（7 项，fixture host/inputs/pins、preflight 多错聚合与 JSON、runtime 双构建字节一致、空 overlay、非法 overlay 失败）；本机 `./tools/build preflight` 通过（13 pin 配置 + 13 cache 未拉取警告）、`tools/build runtime` 双构建 sha256 一致；`tests/` 共 71 项通过。
- macOS CI vanilla XNU + hello 外部模块链接（T-M0-08，验收 commit `27d8dc5`）：新增 `.github/workflows/kernel.yml`（`macos-15-intel`，Xcode 16.2 era toolchain、`MACOS_VERSION=15.3`、`KERNEL_CONFIG=RELEASE`、`ARCH_CONFIG=ARM64`、`MACHINE_CONFIG=VMAPPLE`）：按 `pins/xnu.toml` 检出 pinned `darwin-xnu-build` + `tools/xnu-tree sync`（应用 link hook patch）、链接最小 hello 外部模块对象（`drivers/common/hello/{module.json,hello.c,README.md}`，`-arch arm64e -mkernel`）、输出并校验 `kernel-manifest.json` 与 `kernel.macho` artifact；新增 `kernel/patches/xnu-11215.81.4/link/0001-add-external-module-object-link-hook.patch`（`EXTERNAL_MODULE_OBJECTS` 追加到 `link.filelist`/`nonltolink.filelist`，APSL-2.0 license/series）与 `kernel/manifest.py` + `tests/test_hello_module.py`/`tests/test_kernel_manifest.py`；CI run `52243104410` 成功，artifact `kernel-macho` 的 `kernel.macho` sha256 `07f3d8b7…`（13,499,904 B，含 hello marker），`kernel-manifest.json` `hello_module_linked=true`；本地 `./tools/check` 79 项通过。已知限制：M0 spike 使用 `RELEASE`（`DEVELOPMENT` 的 XNUPOST ABI 测试会触发开源工具链 UBSan verifier 失败，需后续显式处理）。
- `boot/pack` 最小 Android boot v2 打包器（T-M0-09，验收 commit `a916db7`）：新增 `boot/pack/{__init__.py,bootimg.py,pack.py,README.md}`：按公开 AOSP boot image v2 头（1660 B，含 v1 recovery_dtbo 字段与 v2 dtb 字段）实现确定性 pack、解析/校验（magic/version/header_size/page_size 2^k 对齐/section 尺寸与边界/recovery_dtbo_offset/SHA-1 id）、`inspect`/`validate`/`pack` CLI；`pack` 默认从 `boards/raphael/board.toml` 读取 `storage.sector_size` 与 `boot_size_bytes` 约束（可显式 `--page-size`/`--no-board-limit`）；新增 `tests/test_boot_pack.py`（10 项：roundtrip/偏移/确定性/id 校验/可选 section/畸形头部与越界/CLI pack+inspect+validate/board 限制/缺输入失败）。
- `boot/adt` 最小 ADT 生成/校验器（T-M0-10，验收 commit `5eb854a`）：新增 `boot/adt/{__init__.py,adtlib.py,adt.py,README.md}`：解析/序列化 Apple ADT 二进制节点（保留 property length bit31 flag、key/4-byte 对齐），校验根/`/product`/`/chosen` 必需结构与字段；从 `board.toml [adt]` 应用 identity（root `model`/`target-type`/`target-sub-type`/`compatible`、`/product/product-name`、`/chosen/crypto-hash-method`），确定性输出 + manifest（board/template/output sha256、节点/属性计数、identity、updated_properties）；模板默认经 `boards/raphael/firmware.lock.toml` 的 `apple.d22ap.adt` + sha256 解析（私有输入不入库），`--template` 可覆盖；新增 `tests/test_boot_adt.py`（10 项合成 fixture：roundtrip/畸形 ADT/身份生成与保留其他属性/非法 board 字段/私有 lock 解析与篡改/CLI generate+validate）；本机私有模板 smoke 生成/校验通过（186,084 B，sha256 `9e670987…`，nodes 259 / props 3383，证据 `调试记录/2026-12-28-adt-smoke/`，输出不入库）。
- M1 配置真相与校验规则（T-M1-01，验收 commit `0c49448`）：新增 `boards/profiles/{daily,debug,recovery}.toml`（`schema_version = 1`、`name`/`purpose`、`bootargs` 仅引用已登记 boot-arg 名称，初始空）、`boards/raphael/modules.toml`（`[profiles]` → 启用模块，初始仅 M0 链接验证 `common/hello`）、`kernel/subsystems/{core-kernel,platform,cpu,storage,usb}/manifest.toml`（A.2 最小字段：`schema_version`/`name`/`status`/`description`/`depends`/`modules`/`host_tests`/`device_smoke`/`boot_args`/`evidence`/`next_action`/`limits`；`core-kernel` 为 `porting`，其余为 `todo`，`evidence` 为空不虚构，`depends` 为 `platform→core-kernel`、`cpu/storage/usb→platform`）；`tools/check` 新增 `validate_config_truth`：profile/modules/manifest schema 缺字段/坏类型/未知字段失败、`depends` 引用存在且依赖图无环、模块引用存在且禁止路径穿越/绝对路径、boot-arg 全局唯一且 `kind ∈ {daily,debug-only,diagnostic-temp}`、`owner`/`source` 非空、profile 只能引用已登记 boot-arg、`daily` 禁止 `debug-only`/`diagnostic-temp` 并保留诊断参数模式拒绝、未知 profile/arg 失败；新增 `tests/test_profiles_manifests.py`（16 项）覆盖重复 boot-arg、诊断参数进 daily、依赖环/未知依赖、缺 owner/source、坏 profile/manifest/modules 与真实仓库校验；`tests/test_check.py` fixture 同步新 schema；测试总数 115 项。
- 驱动模块框架与主机测试/CI 扩展（T-M1-02，验收 commit `9da98ec`）：新增 `kernel/module_contract.py`（`module.json` v1 契约发现/校验：名称唯一、subsystem manifest 存在、源码/导出头/include_dirs/测试源存在且限定模块目录内、拒绝绝对路径/穿越/符号链接逃逸、依赖存在无环且 enabled profile 依赖闭包完整、跨模块 include 必须声明直接依赖且为导出头、link_check symbol/marker 声明与源码存在性）、`drivers/README.md` 契约/边界/命名/测试 flags 文档、`kernel/ci_modules.py`（按 `boards/raphael/modules.toml` + `module.json` 通用编译启用模块 arm64e kernel 对象并校验 link_check symbol，输出对象列表供 `EXTERNAL_MODULE_OBJECTS`）；`drivers/common/hello` 保留 M0 链接验证并新增 `tests/test_hello.c`（`hello_host`）接入模块主机测试；`tools/check` 接入模块校验；`tools/build drivers` 发现全部模块并编译运行声明的 C/C++ 主机测试（`-std=c11`/`-std=c++17 -Wall -Wextra -Werror -O2`，输出 gitignored `artifacts/drivers/`，编译警告/失败测试非零）；`.github/workflows/kernel.yml` 改为从 `modules.toml` + `module.json` 通用构建/链接启用模块（保留 RELEASE/VMAPPLE 与 hello 链接验证，不再硬编码 hello 路径），`kernel/manifest.py build/validate` 通用生成并对照仓库校验模块列表、module.json/源码/对象 sha256 与每模块 `link_check` marker，`host.yml` 增加 driver host tests 步骤；新增 `tests/test_module_contract.py`（10 项）、`tests/test_drivers_build.py`（6 项）、`tests/test_ci_modules.py`（3 项）并重写 `tests/test_kernel_manifest.py`（8 项），覆盖坏 module.json、缺失源/导出/测试源、路径穿越/绝对路径/符号链接逃逸、重名、依赖环、未声明依赖 include、enabled profile 依赖缺口、编译警告、失败测试、marker/symbol 缺失等失败场景（`tests/test_profiles_manifests.py` 增加 1 项 config truth 模块校验集成测试）；`./tools/check` 139 项通过、`./tools/build drivers` 通过；macOS kernel CI run `52252872999` 成功（host run `52252873063` 成功），artifact `kernel-macho` 的 `kernel.macho` sha256 `ded2bcff92a008af2a7ad1c8e010f75b40dd5cd442fa8cc5ea30b9ed17982b64`（13,499,904 B，`modules_built/modules_linked=true`，hello marker found）；验收 commit `9da98ec`。
- `power-policy` 可移植策略模块（T-M1-03，验收 commit `3e4849b`，实现 `024bd77`）：新增 `drivers/protocol/power-policy/{module.json,README.md,include/power_policy.h,src/power_policy.c,tests/test_power_policy.c}`（C11 纯逻辑，无 MMIO/锁/IOKit/动态分配/libc 调用，SPDX 与来源注释完整）：restart 模式解析（仅精确 `normal`/`bootloader`/`recovery`，非法/未知模式拒绝且不改输出）、PON spare reason 映射（仅采用 `boards/raphael/board.toml` `[power].pon_bootloader_mode=0x2`/`pon_recovery_mode=0x1`，来源 `linux:mainline:arch/arm64/boot/dts/qcom/pm8150.dtsi:52-53`；`normal` 哨兵 0 依据 pinned `reboot-mode.c:22-39,42-53` magic 0 不写）、语义 PON reset type（warm/shutdown/hard，仅枚举无寄存器编码）、restart 计划顺序（bootloader/recovery：spare reason -> hard reset type -> trigger；normal 无 reason 步骤）与 halt/回退计划顺序（主 shutdown reset -> trigger，再回退 hard reset -> trigger）；修正：`pins/linux-reference.toml` mainline 路径新增并核验 `drivers/input/misc/pm8941-pwrkey.c`、`drivers/power/reset/qcom-pon.c`、`drivers/power/reset/reboot-mode.c`（固定 commit `adc218676eef25575469234709c2d87185ca223a`），reset type 映射引用 `pm8941-pwrkey.c:116-128`（`SYS_HALT/SYS_POWER_OFF` -> `SHUTDOWN`，`SYS_RESTART` 非 `REBOOT_WARM` -> `HARD`），spare 写入依据 `qcom-pon.c:15-18,30-40,88-94`；寄存器编码/PS_HOLD 写序列转录进 platform 驱动/`board.toml`、normal 清理语义、warm 触发路径、IMEM magic（pins 无固定来源）与真机验证仍登记待取证；新增 `tests/test_power_policy.py`（4 项：header 常量与 board.toml 一致、reset/PON 驱动路径已 pin 且行号引用存在、交换 bootloader/recovery 映射时 C 测试失败、fallback 排到 primary 前时 C 测试失败）；`kernel/subsystems/platform/manifest.toml` 登记 `protocol/power-policy` 与 host tests 并转 `porting`；`./tools/check` 143 项通过、`./tools/build drivers` 2/2 模块 `power_policy_host` 通过；内核 CI/真机未测；验收 commit `3e4849b`。
- `tools/device` 只读骨架（T-M1-04，验收 commit `43951a3`）：新增可执行 `tools/device`（Python，SPDX BSD-2-Clause-Patent，只读）：`state` 检测 fastboot / USB-ECM SSH / Wi-Fi SSH / offline（`--json` 可机读）；`preflight` 先探测 `fastboot devices`（无设备快速失败），再将 `fastboot getvar all` 重定向到绝对 0600 常规文件（不接管道、不打印 serialno 等字段）后检查 `unlocked`、电量（`battery-voltage`/`battery-soc`）、回退索引记录（默认 `artifacts/boots/index.json`，schema `current{image,sha256}` + `rollback[{image,sha256}]`，`--rollback-index` 可覆盖）与备份引用（`--backup-reference`/环境/config，无私有默认路径），独立失败全部聚合并返回非零；`logs` 监听 UDP 5140 写入绝对路径日志（相对路径按调用 cwd 解析为绝对路径，受 `--duration` 限制，无数据超时非零并给恢复提示）；`ssh -- <cmd>` USB ECM SSH 优先、Wi-Fi SSH 回退（仅 OpenSSH 连接失败 rc=255/超时回退，连接后远端命令非零不重复执行）；SSH 目标/身份仅由 CLI/环境 `RAPHAEL_DEVICE_*`/显式 `--config` TOML 提供，无硬编码私有路径/密钥/真实地址/MAC/序列号；命令有超时（fastboot 超时杀进程组并提示长按电源+音量下 10–15 s 重进 fastboot）；不实现 `ram-boot`/`flash-boot`/`erase`/`overlay`/`reboot`/`shot`，调用明确报未实现非零退出，不调用 `oem lock`/`fetch`；新增 `tests/test_device_tool.py`（21 项，本地 mock fastboot/ssh/loopback UDP fixture，不访问真机/网络/私有输入）覆盖 state 分支、preflight 失败聚合、getvar 非管道文件重定向与权限、相对日志绝对化与收包、无包超时、SSH 回退顺序/环境与配置来源/远端失败不重跑、未实现拒绝、无私有默认泄漏；`./tools/check` 164 项通过；真机测试归 T-M1-16；验收 commit `43951a3`。
- Boot 交接契约与 `boot/menu` 选择器（T-M1-05，验收 commit `71cd8ef`）：新增 `boot/common/include/raphael_boot_contract.h`（freestanding C11 共享 ABI：`RAPHAEL_BOOT_CONTRACT_VERSION = 1`、结果/错误码、一次性启动请求 `raphael_boot_request_t`、boot profile `raphael_boot_profile_t`、内存图 region/map、bootargs/config、ADT base/size、`raphael_boot_handoff_t` 的 version/exact `struct_size`/字段偏移与对齐编译期断言）；`boot/README.md` 说明 stage0→UEFI→menu→DarwinLoader→XNU 数据流与所有权边界；`boot/menu/` 最小配置/选择器（`include/boot_menu.h`、`src/boot_menu.c`：一次性启动请求 `PROFILE` 最高优先级 > 默认 profile > 配置的 fallback 顺序，primary 不重复作为 fallback；请求/配置 bad version、空配置、duplicate entry/fallback、未知 default/fallback/request profile、非法名称/越界数量均明确错误且不改 `*out_selection`，不静默 fallback）；`boot/menu/config.py` 从 `boards/profiles/*.toml` + `boot/menu/menu.toml`（`default_profile = "daily"`、`fallback_order = ["recovery"]`，不复制板级常量）生成确定性 C initializer，校验 schema/profile/policy/ABI 边界；`boot/menu/run_tests.sh` 独立 C11 测试入口与 `tests/test_boot_menu.py`（13 项：C 选择器/优先级矩阵/默认与回退顺序/负例、`-ffreestanding` 编译、错误优先级/反转 fallback/静默 fallback/坏版本接受 mutation 必须失败、生成器确定性/生成头编译选择/非法输入拒绝）；`docs/ARCHITECTURE.md` 目标树补 `boot/common/include/`；`./tools/check` 177 项通过（164 + 新增 13）、`./boot/menu/run_tests.sh` 通过、`python3 boot/menu/config.py generate --root .` 输出 daily/recovery 配置；验收 commit `71cd8ef`。

## 待办（M0）

- [x] `VERSION`（`0.1.0`）与文档口径同步（T-M0-01，验收 commit `a3bebb4`）。
- [x] `boards/raphael/board.toml` 核心 schema（身份/ADT/内存/存储，含来源引用）（T-M0-03，验收 commit `f85929a`）。
- [x] `boards/raphael/board.toml` 外设字段（display/touch/platform power/keys/usb/wifi/bt 等，T-M0-04，验收 commit `5f93f77`）。
- [x] `pins/*.toml`：自研引导链参考规范/测试基线、XNU、Linux 参考、工具链、Wi-Fi/GPU 参考来源、Apple 输入声明（T-M0-02，验收 commit `c3be5b4`）。
- [x] `tools/check` 基线版本（禁项/敏感内容/启动参数/语法）+ `tests/`；后续随 schema/依赖规则扩展（已含 T-M0-03/T-M0-04 board schema 校验）。
- [x] `tools/xnu-tree` sync/verify/export 原型 + 主机测试（T-M0-05，验收 commit `ba12ecf`）。
- [x] `pins/` 下载校验工具 `tools/fetch-inputs`（T-M0-06，验收 commit `ca37de0`）。
- [x] `tools/build` preflight + runtime 最小骨架（T-M0-07，验收 commit `fa918c7`）。
- [x] macOS CI：vanilla XNU 编译 + 最小外部模块链接 hook → `kernel-manifest.json`（T-M0-08，验收 commit `27d8dc5`）。
- [x] `boot/pack` 最小生成/校验/打包 + 测试（T-M0-09，验收 commit `a916db7`）。
- [x] `boot/adt` 最小 ADT 生成/校验 + 测试（T-M0-10，验收 commit `5eb854a`）。

## 待办（M1）

- [x] `boards/profiles/{daily,debug,recovery}.toml`、`boards/raphael/modules.toml`、M1 子系统 manifest 与 `tools/check` 校验规则（T-M1-01，验收 commit `0c49448`）。
- [x] 驱动模块框架与主机测试/CI 扩展（T-M1-02，验收 commit `9da98ec`，kernel CI run `52252872999`）。
- [x] `power-policy` 可移植策略模块（T-M1-03，验收 commit `3e4849b`）。
- [x] `tools/device` 只读骨架（T-M1-04，验收 commit `43951a3`）。
- [x] Boot 交接契约与 `boot/menu` 选择器（T-M1-05，验收 commit `71cd8ef`）。
- [x] `boot/stage0` 最小入口（T-M1-06，验收 commit `8a9b3a5`）。
- [ ] 其余 M1 任务（T-M1-07～T-M1-16、T-M1-PRE-01）见 [`docs/TASKS.md`](TASKS.md)；当前派发 `T-M1-07`。

## 待取证项（board.toml）

- `[memory].xnu_owned_size = 0xbe000000` 目前仅采用 `docs/ARCHITECTURE.md` 附录 A.1 的架构基线；未在新仓流程中从真机/ADT 重新测量，待 M1 引导链/ADT 真机冒烟时复测并更新 `board.toml` 来源。
- ADT 其余 `/chosen` 身份/安全字段（`chip-id`、`unique-chip-id` 实际值、`display-scale`、`osenvironment` 等）由模板保留原值；真机取值/语义待 M1/M2 按证据补齐。
- 外设待取证项（T-M0-04 只落有来源的最小字段，详细时序/寄存器/校准不硬填）：
  - `display`：装机面板具体供应商型号（共享 overlay 同时配置 Visionox R66456 F11 与 Samsung EA8076 F1 系列命令面板）需真机 DSI panel ID/探测确认；完整 on/off 命令负载、reset 上电时序、ESD/亮度曲线留待显示驱动阶段取证。
  - `touch`：`goodix_gt9886_cfg_f11.bin`/`goodix_gt9886_fw_f11.bin` 及 limit 文件为私有固件输入，其内容/长度/校验和未写入 board.toml；逐 GPIO 上电/复位时序需真机或驱动证据。
  - `power`：PON bootloader/recovery spare magic 已按 DTS `mode-bootloader=0x2`/`mode-recovery=0x1` 落入 `protocol/power-policy`（T-M1-03，纯策略）；mainline Linux 驱动 `pm8941-pwrkey.c`（reset type/PS_HOLD）、`qcom-pon.c`（spare 写入）与 `reboot-mode.c`（normal magic 0）已 pin 进 `pins/linux-reference.toml` 并由模块引用行号；这些寄存器偏移/位域/移位与 PS_HOLD 写序列尚未转录进 platform 驱动/`board.toml`，normal 清理语义、warm reset 触发路径、真机验证、IMEM magic（pins 无固定来源）、充电 step/温控/电池曲线与 fuel gauge 校准待 T-M1-10/规格书/真机证据；`usb_icl_ua=2800000` 仅记录 DTS 值。
  - `keys`：音量上使用 `pm8150_gpios 6`（active-low/debounce 15 ms），音量下来自 PM8150 PON RESIN；长按复位/PON 组合语义待真机验证。
  - `usb`：`usb2_phy0` 的 `param-override-seq` 未写入 board.toml；Type-C/extcon 角色检测与 CDC-ECM gadget 细节待 M1 USB 子系统取证。
  - `wifi`：驱动要求的 5 个 supply 名（`vdd-0.8-cx-mx` 等）的板级 PMIC/GPIO 映射与上电时序未在固定 board DTS 中定位；固件加载/QMI 校准为私有输入，后续按 `firmware.toml`/模块阶段处理。
  - `bluetooth`：UART 基址/时钟与三条 BT LDO 供电已记录；UART 波特率/流控/唤醒 GPIO 与 H4BC 传输细节待 M3 蓝牙阶段取证。

## 私有输入准备（仓库外/`inputs/`，不入库）

- [x] iOS 18.7.8 iPhone11,8 (22H352) IPSW 与 SHA256（8.68 GB，校验通过）。
- [x] Apple D22AP ADT 模板（`DeviceTree.d22ap.im4p` + `base-d22ap.adt`，校验通过）。
- [x] Wi-Fi/ADSP/BT/GPU 固件盘点、复制到 `inputs/firmware/` 并生成 SHA256 manifest + 本机 lock（61 个文件全部通过）。
- [x] 关键分区备份 `MANIFEST.sha256` 52/52、官方线刷包 SHA256+MD5、原 GPT 备份哈希校验。
- [ ] 当前设备状态/回退镜像现场记录（设备当前未连接；连接后补齐 `device.lock.toml` 并做一次只读 preflight）。
- 说明：私有输入细节见本地 `inputs/README.md`、`inputs/manifests/verification.txt` 与 `boards/raphael/firmware.lock.toml`（均 gitignored）。

## 设备工具设计约定（T-M1-04）

- 日志输出路径必须绝对化，避免子进程 chdir 后写到错误目录（`tools/device logs` 已按调用 cwd 解析为绝对路径并打印）。
- `fastboot getvar all` 输出重定向到绝对常规文件（0600），不接管道、不打印 serialno 等字段；`oem lock`/`fetch` 永不允许。
- 后续 `ram-boot` 等 fastboot 命令的 `OKAY` 可能出现在 stderr，判定需合并 stdout/stderr；未实现子命令保持明确非零报错，不伪装成功。
- 旧仓代码按重开发前提丢弃，本工具仅按新仓任务卡与架构约定实现。

## 引导菜单测试入口（T-M1-05）

- 契约/选择器独立 C11 主机测试：`./boot/menu/run_tests.sh [output-dir]`（默认输出 gitignored `artifacts/boot-menu/`；等价命令 `cc -std=c11 -Wall -Wextra -Werror -O2 -Iboot/common/include -Iboot/menu/include boot/menu/src/boot_menu.c boot/menu/tests/test_boot_menu.c -o /tmp/boot_menu_host && /tmp/boot_menu_host`）。
- Python 回归（`./tools/check` 自动执行）：`python3 -m unittest tests/test_boot_menu.py -v`（13 项）。
- 菜单配置生成（确定性 C initializer）：`python3 boot/menu/config.py generate --root . --output artifacts/boot-menu/menu_config.h`；校验 `boards/profiles/*.toml` + `boot/menu/menu.toml`，未知/重复 profile、坏版本、越界均非零失败。

## 引导 stage0 入口（T-M1-06，验收 commit `8a9b3a5`）

- 新增 `boot/stage0/`：`include/stage0.h`（freestanding C11 payload/context ABI、`RAPHAEL_STAGE0_PAYLOAD_MAGIC = 0x31305352`、`RAPHAEL_STAGE0_FORMAT_VERSION = 1`、72 B header/104 B context 编译期布局断言）、`src/stage0.c`（纯逻辑：按字节小端读取、严格 payload 边界/长度/标志/保留字段、region 非零/类型/属性/溢出/两两重叠（`OVERLAP`）检查、`next_entry` 4 字节对齐且落在 USABLE/RESERVED/BOOTLOADER 区域、ADT 非零且完整落在 ADT 类型区域、一次性请求规范化校验并原样转发、构造 `raphael_boot_handoff_t` version/struct_size/memory_map/ADT 与 `request`/`next_entry`；失败不改调用方存储且不跳转）、`src/stage0_main.c`（.bss context + `raphael_stage0_enter` 胶水）、`arch/aarch64/entry.S`（ABL `x0=payload base`/`x1=payload size` 入口、4 KiB 静态栈、失败 `wfe` 停住、`raphael_stage0_arch_jump` 以 `x0=handoff`/`x1=request` 跳转下一阶段）、`arch/aarch64/linker.ld`（LMA 0、PC 相对可重定位布局）、`build.sh`、`run_tests.sh`、`tests/test_stage0.c`、`README.md`；更新 `boot/README.md` 与 `pins/boot.toml` stage0 测试基线（不 pin 上游代码）。
- host tests：C11 `./boot/stage0/run_tests.sh` 覆盖合法 NONE/PROFILE payload、请求原样转发/优先级、参数/NULL/对齐失败、截断/坏 magic/格式与请求/合同版本/header_size/total_size/flags/reserved/请求 kind 与 profile 规范化/region 数量/零尺寸/未知 kind/属性/溢出/重叠/`next_entry`/ADT 全部失败路径、失败不跳转且输出不变、最大 32 region 与端点边界接受、交接字段/版本/struct_size/reserved 清零；Python `tests/test_boot_stage0.py`（9 项，接入 `./tools/check`）覆盖 C 测试、freestanding 无 libc include/无未定义符号、mutation（请求降级/边界与重叠/版本与交接版本/失败仍跳转必须失败）、stage0→menu 一次性 PROFILE 请求优先于默认 profile 且未知 profile 明确失败、aarch64-none-elf 交叉编译双次字节一致/ELF AArch64/无未定义符号。
- 交叉编译（产物仅输出 gitignored `artifacts/boot-stage0/`，不入库）：`./boot/stage0/build.sh [output-dir]`，显式 flags 为 `clang --target=aarch64-none-elf -std=c11 -Wall -Wextra -Werror -O2 -ffreestanding -fno-builtin -fno-stack-protector -fno-asynchronous-unwind-tables -mgeneral-regs-only` + `ld.lld -m aarch64elf --no-undefined --fatal-warnings -T boot/stage0/arch/aarch64/linker.ld -e raphael_stage0_entry` + `llvm-objcopy -O binary`；本机验证见本轮报告（对象/ELF/bin 哈希由主控回填）。
- 未测/遗留：ABL payload/加载地址集成与 `tools/build boot` 打包归 T-M1-09；UEFI 入口/运行时归 T-M1-07；DarwinLoader/XNU 入口/内核 jump 归 T-M1-08；真机 RAM 行为归 T-M1-16；无内核入口/jump 实现。

## 变更记录

- 2026-12-28 T-M0-01：按 ADR-0003/0004/0005 同步文档口径；新增 `VERSION`（`0.1.0`）；接入 `docs/TASKS.md` 任务看板入口；待办移除已完成的 `host.yml` 项。
- 2026-12-28 T-M0-02：新增 `pins/*.toml` 源锁定与 `tests/test_pins.py` 主机测试；更新 pins 待办为已完成；验收 commit `c3be5b4`。
- 2026-12-28 T-M0-03：新增 `boards/raphael/board.toml`（核心 schema + `sources`）与 `tests/test_board.py`；`tools/check` 增加 board schema/来源/几何/敏感值校验；登记 `xnu_owned_size` 等待取证项；验收 commit `f85929a`。
- 2026-12-28 T-M0-04：补全 `boards/raphael/board.toml` 外设（display/touch/power/keys/usb/wifi/bluetooth）最小事实与 `sources`；扩展 `pins/linux-reference.toml` 路径、`tools/check` schema 与 `tests/test_board.py` 失败用例；登记外设待取证项；取证记录 `调试记录/2026-12-28-board-peripherals/`；验收 commit `5f93f77`。
- 2026-12-28 T-M0-05：新增 `tools/xnu-tree`（sync/export/verify 原型，本地缓存 + Git 提交式补丁导出/重建校验）、`tests/test_xnu_tree.py` 与 `kernel/patches/xnu-11215.81.4/` 空系列骨架；更新待办；验收 commit `ba12ecf`。
- 2026-12-28 T-M0-06：新增 `tools/fetch-inputs` 与 `tests/test_fetch_inputs.py`（8 项，本地 fixture）；`.gitignore` 增加 `research/inputs/`；更新待办；验收 commit `ca37de0`。
- 2026-12-28 T-M0-07：新增 `tools/build`（preflight/runtime）、`runtime/overlay.toml`、`runtime/build.py` 与 `tests/test_build.py`（7 项）；`host.yml` 增加 runtime skeleton 构建；更新待办；验收 commit `fa918c7`。
- 2026-12-28 T-M0-08：新增 macOS `kernel.yml`、link hook patch、`drivers/common/hello`、`kernel/manifest.py` 与主机测试；CI run `52243104410` 构建 `kernel.macho`（sha256 `07f3d8b7…`）含 hello marker；更新待办与 core-kernel 状态；验收 commit `27d8dc5`。
- 2026-12-28 T-M0-09：新增 `boot/pack` Android boot v2 packer/parser/validator 与 `tests/test_boot_pack.py`（10 项）；更新待办；验收 commit `a916db7`。
- 2026-12-28 T-M0-10：新增 `boot/adt` ADT 生成/校验器与 `tests/test_boot_adt.py`（10 项）；本机私有模板 smoke 通过（生成 186,084 B，证据 `调试记录/2026-12-28-adt-smoke/`）；更新待办；验收 commit `5eb854a`。
- 2026-12-28 T-M1-01：新增 `boards/profiles/{daily,debug,recovery}.toml`、`boards/raphael/modules.toml`、`kernel/subsystems/{core-kernel,platform,cpu,storage,usb}/manifest.toml`；`tools/check` 增加 profile/modules/manifest/boot-arg/依赖图/模块引用校验；新增 `tests/test_profiles_manifests.py`（16 项）并同步 `tests/test_check.py` fixture；`./tools/check` 115 项通过；验收 commit `0c49448`。
- 2026-12-28 T-M1-02：新增 `kernel/module_contract.py`、`drivers/README.md`、`kernel/ci_modules.py`；`tools/check` 接入 module.json v1 校验；`tools/build drivers` 编译运行模块主机测试；hello 增加 `hello_host` C 测试；`kernel/manifest.py` 通用 build/validate 与 `kernel.yml` 按 `modules.toml` + `module.json` 构建/链接启用模块；新增 `tests/test_module_contract.py`（10）、`tests/test_drivers_build.py`（6）、`tests/test_ci_modules.py`（3），重写 `tests/test_kernel_manifest.py`（8）、`test_profiles_manifests.py` 增 1 项；`./tools/check` 139 项通过、`./tools/build drivers` 通过；kernel CI run `52252872999` 成功（kernel sha256 `ded2bcff92a008af2a7ad1c8e010f75b40dd5cd442fa8cc5ea30b9ed17982b64`）；验收 commit `9da98ec`。
- 2026-12-28 T-M1-03：新增 `drivers/protocol/power-policy`（`module.json`、`README.md`、`include/power_policy.h`、`src/power_policy.c`、`tests/test_power_policy.c`）与 `tests/test_power_policy.py`（4 项）；实现 restart 模式解析/拒绝、PON spare reason 映射（bootloader 0x2/recovery 0x1）、语义 PON reset type、restart 与 halt/fallback 计划顺序；登记 PON 寄存器/PS_HOLD 等待取证项；更新 `kernel/subsystems/platform/manifest.toml`、`docs/SUBSYSTEMS.md`、`drivers/README.md`；`./tools/check` 143 项通过、`./tools/build drivers` 2/2 通过；主控复核补充 `pins/linux-reference.toml` 来源（commit `3e4849b`）；验收 commit `3e4849b`。
- 2026-12-28 T-M1-03 修正：`pins/linux-reference.toml` mainline paths 增加 `drivers/input/misc/pm8941-pwrkey.c`、`drivers/power/reset/qcom-pon.c`、`drivers/power/reset/reboot-mode.c`（固定 commit `adc218676eef25575469234709c2d87185ca223a`，raw 核验）；`power_policy_pon_reset_type_for_restart` 的 hard 语义映射与 halt 主/回退 reset type 按 `pm8941-pwrkey.c:116-128` 引用（`:117-120` SHUTDOWN、`:121-127` SYS_RESTART 非 REBOOT_WARM HARD），spare/normal 语义引用 `qcom-pon.c:15-18,30-40,88-94` 与 `reboot-mode.c:22-39,42-53`；更新 README/headers/comments 与 `tests/test_power_policy.py`（4 项，新增 pin/行号引用回归）；`./tools/check` 143 项通过、`./tools/build drivers` 2/2 通过。
- 2026-12-28 T-M1-04：新增可执行 `tools/device`（只读 `state`/`preflight`/`logs`/`ssh`；未实现子命令明确拒绝）与 `tests/test_device_tool.py`（21 项，mock fastboot/ssh/loopback UDP fixture）；更新 `docs/HOST-SETUP.md` 使用说明与 `docs/SUBSYSTEMS.md` 设备只读观测入口说明；`./tools/check` 164 项通过；验收 commit `43951a3`。
- 2026-12-28 T-M1-05：新增 `boot/common/include/raphael_boot_contract.h`、`boot/README.md`、`boot/menu/{menu.toml,config.py,include/boot_menu.h,src/boot_menu.c,tests/test_boot_menu.c,run_tests.sh,README.md}` 与 `tests/test_boot_menu.py`（13 项）；`docs/ARCHITECTURE.md` 目标树补 `boot/common/include/`、`docs/SUBSYSTEMS.md` 记录引导契约与菜单状态；`./tools/check` 177 项通过、`./boot/menu/run_tests.sh` 通过、生成器确定性；验收 commit `71cd8ef`。
- 2026-12-28 T-M1-06：新增 `boot/stage0/{include/stage0.h,include/stage0_arch.h,include/stage0_arch_defs.h,src/stage0.c,src/stage0_main.c,arch/aarch64/entry.S,arch/aarch64/linker.ld,tests/test_stage0.c,run_tests.sh,build.sh,README.md}` 与 `tests/test_boot_stage0.py`（9 项）；更新 `boot/README.md`、`pins/boot.toml` stage0 测试基线；`./boot/stage0/run_tests.sh` 通过、`./boot/stage0/build.sh` aarch64-none-elf 交叉编译双次字节一致且无未定义符号、`./tools/check` 186 项通过；验收 commit `8a9b3a5`。

## 已知限制/决定

- 旧仓代码、补丁、脚本、rootfs 覆盖、产物不复用。
- 5G WCN3990 闭源固件与真关机问题不在 M0 范围，后续按根因流程登记/排查。
- 旧迁移仓 `../UniXNU-raphael-next` 已加 `DEPRECATED.md` 并打 tag `archive-20261228` 归档（该仓本地无 GitHub 远端可用）；旧主仓 `../UniXNU-raphael-iOS18-K20Pro` 保留不动，继续作为手机当前系统/救砖来源直到新系统验收。
- branch 策略：`main` + 短生命周期特性分支，不设长期 `dev` 分支，不做 GitHub 分支保护。
