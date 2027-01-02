# M1/M2 完整 Pre-mortem 核对清单

> 日期：2026-12-31
> 依据：用户决策 2（旧仓只作问题线索/标题清单，禁止复制旧仓代码、补丁文本、
> 脚本、二进制；每项必须用 pinned XNU / Linux / 本仓源码 / 真机证据重新取证）。
> 本轮先完成**主机侧完整清单**与证据核对（历史文档，写于 2026-12-31 retry-10 前；文中「当前 offline/玫瑰 halt」「待 retry-10」均为当时背景，retry-10 已于 2026-12-31 执行并越过 `arm_init` 蓝标）。
> **当前时效以 [`docs/STATUS.md`](STATUS.md) 和 `docs/tasks/M1/T-M1-81.md` 为准**：设备当前在 `fastboot`，已推进至 `ml_wait_max_cpus` 卡点（`T-M1-81`），请勿按本文重做 retry-10 或要求用户做玫瑰 halt 恢复。
>
> 旧仓线索范围：`../UniXNU-raphael-iOS18-K20Pro/xnu/patches-11215/` 的 264 个
> `.patch`、若干 `stage-*.sh` 与 `hakios.*` 辅助源文件；仅读取文件名/标题作
> 分类线索，未复制内容。

## 0. 状态图例与总判定

- `[x]` 已在本仓/pinned 源核对并有主机测试或 CI 证据（不代表真机验收）。
- `[~]` 部分覆盖/主机路径已实现，仍缺真机或关键条件验证。
- `[ ]` 未闭合风险/待立项实现。
- `[-]` 明确不适用（已被本仓架构替代或本阶段非目标）。

**当前总判断**：M1 Gate 尚未通过。内核已能从 `fastboot boot` 进入开源
`start.s` 入口（retry-9 玫瑰 `XNU_START_ENTRY`），但 `arm_init` 蓝标及后续
bringup/8 核/RTC/UFS+HFS+/USB 日志均未出现；retry-10 镜像（含 32 MiB L2
block 对齐修复与新的直通链）待用户将手机从玫瑰 halt 重进 fastboot 后单次
RAM 启动。M2 主机侧已基本建成，真机 rootfs/launchd/overlay/AMFI 全部待测。
最可能阻塞 M1→M2 的根因域按优先级：**XNU 早期 MMU/physmap/timer/GIC/SMP →
UFS/HFS 根挂载 → 早期日志通道 → AMFI/exec/sandbox 用户态**。

---

## A. 构建、机器配置、XNU 源码与工具链

| ID | 旧仓线索（仅编号/标题） | 本仓/pinned 核对 | 状态与下一步 |
| --- | --- | --- | --- |
| A1 | `0004-sweet-machine-config`、`0005-sweet-skip-ubsan-verifier`、`0006-sweet-master-config-open-source-asm-pmap` | `config/MASTER.arm64.raphael:14-40,71` 按 `MASTER.arm64.MacOSX` 派生，含 `nos_arm_asm`/`nos_arm_pmap`、`raphael_hfs`、空 `CPU_COUNTERS_BASE`/`PARAVIRT_BASE`；`tools/xnu-tree verify` 7 patches tree `0e38f718…`；kernel CI `52875929901` 成功（`590949c0…`，无 KDK/VMAPPLE/PAC） | `[x]` 主机/CI；iPhoneOS 基线见 `docs/IPHONEOS-BASELINE-REVIEW.md`。`[ ]` DEVELOPMENT 配置的 UBSan verifier（旧 0005 线索）仍只走 RELEASE 规避，留有独立任务；本阶段不弱化 verifier |
| A2 | `0007-sweet-stub-apple-internal-headers`、`0008-sweet-fill-closed-lib-gaps-kpc-stub`、`0009-sweet-drop-apple-soc-only-exports` | `core/0001` 过滤 `config/RAPHAEL.unavailable.exports` 37 项 Private/Tightbeam/IOMMU 导出；`config/Makefile:48-73` 仅 RAPHAEL 过滤；CI 链接通过、manifest 校验 13 模块 marker 命中 | `[x]` 无 KDK 强制加载/无假符号；`[ ]` 运行期调用缺失 Apple-only 导出（如 TrustCache/IOMMU/PMAP_CS）可能 panic，需随 M1/M2 真机失败逐项定位，不得用空桩静默成功 |
| A3 | `0013-sweet-kmem-rng-without-corecrypto`、`0014-sweet-kernel-hmac-prng`、`0020-sweet-portable-aes-cbc`、`0023-sweet-builtin-sha256-for-libkern`、`0027/0032/0033-sweet-bearssl-*` | pinned `osfmk/prng/prng_random.c:34-134,256-...` 依赖 `corecrypto` 的 `cckprng/HKDF/SHA256/SHA512`；`seed_params` 通过 `PE_get_random_seed(seed, SEED_SIZE=32)` 取 bootloader seed，不足 32 字节直接 panic；`config/MASTER.arm64.raphael:65` 保留 `config_kec_fips crypto_sha2 config_img4` | `[~]` CI 链接通过；**设备真机尚未到该路径**。`[ ]` 需在 retry-10/arm_init 蓝标后验证 ADT `/chosen` random seed 属性与 early_random；若无 seed 或 crypto 实现缺口，按根因补最小来源化方案（不复制旧 BearSSL 补丁） |
| A4 | `0019-sweet-builtin-pthread`、`0023-*`（libkern 依赖缺口） | 当前 kernel CI `RELEASE` 链接成功；内核内 pthread 相关消费方仍待 `bsd_init`/IOKit 真机路径验证 | `[ ]` M1/M2 触发器：`bsd_init` 或 kext 符号失败；先看 pinned XNU 配置，不盲目加内置库 |
| A5 | `0057-sweet-no-ext-resolver`、`0302-sweet-macos-ext-resolver`、`0302-*geoblock*`、`0303-*usbctl*` | 新仓 `KAUTH`/resolver 行为：当前 `core/0006` 之前/之后无 resolver 专项补丁；旧仓 0302/0313 线索说明 `config_ext_resolver` 下无 resolver 的 0.5s 睡眠风险；本仓 `iPhoneOS` 复核保留 MacOSX 选项，不直接删配置 | `[ ]` M2 用户态 Settings/launchd 验证时复核 `kauth_cred_cache_lookup`（pinned XNU `bsd/kern/kauth_cred.c` 路径）与 rootfs identitysvc；若复现按根因补丁，禁止无依据重试 |
| A6 | `0292-sweet-link-extra-objects`、各 `stage-*.sh`（0019/0020/0026/0268/0274/0290/0292/0302/0303/0314/0316） | 本仓 ADR-0001/0002 禁 `stage-*.sh`；改为 `kernel/setup/10-stage-hfs-source.py` + `tools/xnu-tree` 补丁提交工作流；`tools/check` 禁止旧仓引用/脚本 | `[x]` 流程合规；`[ ]` 每次新增源必须更新 `pins/*.toml` 并保留 `.license` |

---

## B. XNU 早期启动：MMU/内存/physmap/异常/平台专家

| ID | 旧仓线索 | 本仓/pinned 核对 | 状态与下一步 |
| --- | --- | --- | --- |
| B1 | `0011-sweet-physmap-alignment-padding` | pinned `osfmk/arm64/arm_vm_init.c:1889-1926`：在 `ARM_LARGE_MEMORY && !XNU_MONITOR`（当前 RAPHAEL 正是此组合）下 `physmap_l1_entries = ((real_phys_size + ARM64_PHYSMAP_SLIDE_RANGE) >> L1_SHIFT) + 1`，`physmap_end = physmap_base + real_phys_size`，**没有** old 0011 所加的 `PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE` 对齐 padding；`arm_vm_physmap_slide`（`:1513-1538`）按 block offset 调整 VA，最大可多消耗 PTOV 个 twig；`:1610,1637` 有 `assert(temp_ptov_table[last].va+len <= physmap_end)` 约束 | `[~]` **已由 `T-M1-PRE-02` 主机证明确认边界缺陷**（见 [`physmap-alignment-analysis.md`](physmap-alignment-analysis.md)，并经主控逐行 C ground-truth 复核）：RAPHAEL `ARM_LARGE_MEMORY=1 && XNU_MONITOR=0` 下当 `G < 32 MiB` 时 65504/65536 页对齐 slide 使末 PTOV 条目越过 `physmap_end`（retry-10 暂定几何 `G=0xD58000`）；CI `RELEASE` 无 `MACH_ASSERT` 不在 `:1637` panic，但 `physmap_end` 与实际映射不一致（`copyio`/`pmap`/`lowGlo` 边界）。**XNU 补丁尚未实施**：待 retry-10 真机结果后按报告 §5 提案（`physmap_align_pad` 同步加入 `physmap_l1_entries` 与 `physmap_end`）经 `tools/xnu-tree` 立卡实施并进 kernel CI |
| B2 | retry-7/8/9 布局根因（非旧补丁；本仓 `1d515c6`） | `start.s:421-440` `create_l2_block_entries` 16 KiB 粒 32 MiB L2 block 只编码块对齐物理基址；`proc_reg.h:1340 ARM_16K_TT_L2_SIZE=0x02000000`；`boot/device/layout.py` 已加 `XNU_BOOTSTRAP_L2_BLOCK_SIZE` 对齐 padding（`kernel_base=0x81004000`、`xnu_virt_base=0xfffffe0006000000`）；retry-10 镜像已构建待设备恢复 | `[~]` 主机/双构建/manifest 校验通过；`[ ]` 真机 retry-10 验证蓝标/后续；不要回退 padding/对齐关系 |
| B3 | `0012-sweet-keep-debug-console-after-ttbr0`、`0010-sweet-early-framebuffer-debug`、`0039-coredump-default-off`、`0043-sweet-console-crash-log`、`0047-sweet-persistent-console-log`、`0195-sweet-early-console-log-only`、`0172-sweet-log-while-console-disabled` | 当前设备链阶段色在 boot chain/XNU 入口：`start.s` 玫瑰写屏（T-M1-34/35），`arm_init` 蓝标（T-M1-32/35）/bringup 色；没有 UART/serial console 后端，也没有 `ttbr0` 后控制台/持久日志；M1-30 USB/CDN-ECM 日志只在 `bsd_init` `net_init_run()` 后启动（core/0004，pinned `bsd_init.c:873-878,880-913`） | `[ ]` **关键盲区**：`arm_init` 蓝标后到 bringup/bsd_init 前任何 panic/挂起无日志（只有屏幕色/故障页，而 XNU 异常不使用 boot chain 的 VBOR 故障页）。需 M1-16 后续/新任务增加可用的早期日志出口（先查清 SM8150 UART/内存诊断/显示缺页），或延后失败用 retry-10 观察颜色边界再定 |
| B4 | `0016-sweet-device-tree-platform-expert`、`0017-sweet-device-tree-virtual-timer-irq`、`0065-sweet-smp-psci`、`0078-sweet-smp-8-cores` | pinned `pexpert/arm/pe_init.c:408-444` 消费 `deviceTreeP`/Length；D22AP ADT 缺 `/chosen dram-base/dram-size` 已由 `core/0001` `arm_init` fallback（须联动 `board.toml [memory]` 暂定 `0xbe000000`）；`board.toml [cpu]` 已来源化 `timebase_frequency_hz=19200000`、8 核，`boot/adt` 修正（`2ba34b7`） | `[~]` retry-9 已到玫瑰；retry-10 验证 `arm_init` 蓝标；`[ ]` `xnu_owned_size=0xbe000000` 仍是 `spec:docs/ARCHITECTURE.md#A.1` 暂定值，需真机/内存证据；ADT 结构与 `timebase-frequency` 需真机复核 |
| B5 | `0017-sweet-device-tree-virtual-timer-irq`、`0294-sweet-gic-spi-dispatch`、`0018-sweet-boot-cpu-driver` | pinned `pexpert/arm/pe_identify_machine.c:190-243` 仅当 ADT 存在 `interrupt-controller/master` 与 `device_type=timer` 才映射 `gPicBase/gTimerBase`；`pexpert/arm/pe_fiq.c:15-176` 由 `HAS_GIC_V3` 控制，而该宏只在 `pexpert/pexpert/arm64/VMAPPLE.h:40` 定义，`RAPHAEL.h:42-59`/`board_config.h` 未定义 → `pe_init_fiq()` 为空实现；`pe_arm_init_timer`（`:246-273`）在 arm64 注册 `empty_funcs`/`ml_init_timebase` 且需 `args!=NULL`；`RAPHAEL.h:49` 有 `ARM_ARCH_TIMER` | `[ ]` **高优先 M1 风险**：即使 retry-10 到 `arm_init` 蓝标，定时器中断/异常向量/GICv3(v3 GICD/GICR, Group1 NS IRQ)/IPI 尚未适配。D22AP ADT 只有 `/arm-io/aic`（见旧仓 0017/0294 线索）不等于 Apple AIC；需按 pinned mainline Linux `sm8150.dtsi` GIC/arch timer 与 ARM GICv3 规范实现最小 GIC+timer route（M1-16 后续任务），不能假设 `pe_init_fiq` 可用 |
| B6 | `0018-sweet-boot-cpu-driver`、`0065/0078-sweet-smp-*`、`0171-sweet-cpu-xnu11215-processor-boot` | pinned `iokit/Kernel/arm/AppleARMSMP.cpp:272-288` 的 `PE_cpu_start_internal` 依赖 Apple `gPMGR->enableCPUCore`；`iokit/Kernel/IOCPU.cpp:68-237` 非 `USE_APPLEARMSMP` 路径未提供 SM8150 PSCI 启动；新仓 `drivers/board/raphael/bringup/src/raphael_bringup.c:306-317` 只做 `sm8150_cpu_init` + `sm8150_cpu_prepare_clocks`，**未调用** `drivers/soc/sm8150/cpu/src/sm8150_cpu.c:313 sm8150_cpu_start_secondaries`；`drivers/soc/sm8150/cpu` 已实现 PSCI CPU_ON/拓扑 API（host test） | `[ ]` M1 Gate 要求的 8 核尚未接通：需在 bringup/XNU 适配中加入 PSCI CPU_ON 启动 secondary（入口/参数/栈）+ GIC IPI 路由 + 第二核镜像约定；真机证据（8 核 online）待后续 |
| B7 | `0304/0311/0315` 等（Power/reset 交叉项，见 H 节） | `core/0001` 的 `arm_init` hook 只做外部 bringup；无自定义 `platform_quiesce` 等 | `[ ]` 见 H 节 |

---

## C. 信任链、AMFI、codesign、root 卷与 exec/用户态

| ID | 旧仓线索 | 本仓/pinned 核对 | 状态与下一步 |
| --- | --- | --- | --- |
| C1 | `0015-sweet-unavailable-trust-cache-runtime`、`0025-sweet-builtin-amfi-no-entitlements`、`0035-sweet-amfi-entitlements-platform-binaries`、`0036-sweet-amfi-cs-signed`、`0099-sweet-amfi-named-policy` | pinned `bsd/kern/kern_trustcache.c:36-45,98-108,306-314,477-485` 运行期要求 `img4if`/`amfi` 非空且 `amfi->TrustCache.version >= 2` 否则 panic；`config/RAPHAEL.unavailable.exports` 过滤 PMAP 相关私有导出；新仓无 AMFI/trustcache 适配补丁，rootfs 仅用 `ldid -Cadhoc` 签名 | `[ ]` M2 高风险：M1 root 挂载补丁跳过了 sealed root/auth 检查，但 launchd/平台二进制/kext/AMFI 路径未在真机验证；先 M2-16 收集 `SecTaskLoadEntitlements`/AMFI 日志，按根因补最小策略（不要以空桩隐藏权限失败） |
| C2 | `0038-sweet-applekeystore`、`0055-sweet-aks-ext-state-sampler-depth`、`0238-sweet-aks-key-wrap` | 新仓 `core/0002` 的 HFS 兼容头移除了 AppleKeyStore include/声明；无 AKS 驱动/daemon 适配；M1 根卷访问不依赖 keybag | `[ ]` M2 用户态/加密数据/AC 电源密钥路径待验证；按需实现，不在 M1 伪造 AKS |
| C3 | `0025/0035/0036/0099`（AMFI）、`0050-sweet-sandbox-policy`、`0116/0136-sweet-sandbox-*`、`0250-sweet-sandbox-skywalk-privileges`、`0296-sweet-quarantine-policy`、`0303-sweet-macos-sandbox-sentinel-quarantine` | `userland/` 已从零实现工具/Safari 修复/CI 签名（T-M2-11/12/19），根信任/沙箱/容器路径在真机未测；`runtime/overlay` 生成的 plist/服务策略待 T-M2-16 | `[ ]` M2：真机验证 launchd/containermanagerd/Settings/Safari/沙箱/Quarantine；旧仓沙箱宽松补丁仅是失败线索，不能直接照搬 |
| C4 | `0029-sweet-unsealed-root-volume`、`0031-sweet-read-write-root`、`0052-sweet-hfs-rename-swap`、`0155-sweet-hfs-inconsistent-sites`、`0041-sweet-hfs-link-notes` | 新仓 `core/0002` 内置 Apple OSS HFS；`core/0003` 只读 bdevsw/`vfs_mountroot()` 并跳过 `IOSecureBSDRoot`/rootauth 降级；`core/0005` 开放 HFS rw + `DKIOCSYNCHRONIZE`/flush；host tests 通过；pinned `bsd_init.c:993-1015` 的 OSX arm64 rootauth 分支已核对 | `[~]` M1 只读根/ext4? 待真机 UFS+HFS 挂载验证；`[ ]` HFS rename swap/链接一致性/异常断电 durability 未在真机验证；M2 用户态写根卷前必须有备份/回退与 fsck/只读降级预案 |
| C5 | `0131-ios18-arm64e-exec`、`0135-ios18-dyld-pager-arm64e-nopac`、`0141-sweet-fjcvtzs-emulation`、`0146/0147/0148/0149/0150/0151/0152` exec/launchd/sampler、`0144/0145` syserr trace、`0295-sweet-sigill-trace`、`0170-sweet-xnu11215-api-fixes` | 当前内核用 zero-PAC arm64e 编译（`MakeInc.def` `-fno-ptrauth-*`）；用户态由 Xcode iPhoneOS arm64e 构建（CI）；Safari/WebContent 在 rootfs 用 NoJIT 策略（T-M2-12）；但 pinned `bsd/kern/kern_exec.c:1428-1434,1477-1524,7728-7767` 有 `PLATFORM_IOS`/`XNU_TARGET_OS_OSX` 分支，且 FJCVTZS 指令在 ARMv8.2 Cortex-A76/A55 上是否可用未实测；无 `arm64e` exec/dyld pager 专项内核补丁 | `[ ]` M2 高风险：真机 launchd/Safari/JSC 如报 SIGILL/exec/AMFI 失败，按栈回溯与反汇编定位（优先检查 JSC LLInt FJCVTZS、PAC/JIT、platform binary 判定、dyld pager）；禁止先加宽泛 SIGILL 吞错 |
| C6 | `0039-sweet-coredump-default-off`、`0040-sweet-iowatchdog`、`0045-sweet-iowatchdog-pmu-primary` | 新仓 `BSD_BASE` 仍含 `config_coredump`（`MASTER.arm64.raphael:36`/MacOSX `BSD_BASE`），无默认关闭 coredump/自定义 watchdog 适配；M1 无用户态崩溃循环证据 | `[ ]` M2 观测：启动失败/崩溃时先确认是否 coredump 落盘或 IOWatchdog 误触发；需要证据后按平台语义接入，不启用无依据的默认关闭补丁 |

---

## D. 存储：UFS、HFS+、根卷与 durability

| ID | 旧仓线索 | 本仓/pinned 核对 | 状态与下一步 |
| --- | --- | --- | --- |
| D1 | `0028-sweet-ufs-root-device`、`0030/0031` UFS 写/root rw、`0069-sweet-ufs-faster`、`0083-sweet-root-ufs-trace`、`0173-sweet-ufs-dma-maintenance-selftest`、`0222-sweet-ufs-durability-syncer-diag` | 新仓 `drivers/soc/sm8150/ufs`（portable core + backend + XNU glue，T-M1-25/T-M2-05）host tests 全过；`kernel/subsystems/storage/manifest.toml` 记录：UFSHCI/QMP PHY/reset/clock/DMA read+write+flush 后端、HFS+ rw 挂载、write whitelist userdata；**无真机设备证据**；GDSC/AUX/CLKREF/SMMU/ICE/中断/完整枚举/gear 协商未实现 | `[ ]` M1 Gate 核心：retry-10 蓝标后按 bringup 顺序验证 SPMI/GCC/RPMh/UFS/HFS 挂载与只读/写能力；优先记录失败步骤/寄存器日志，不盲试 |
| D2 | `0034-sweet-ufs-dma-above-4g` | 旧仓线索指出必须检查 UFS `CAP_64AS`（CAP bit24）防止 DMA 物理地址 ≥4 GiB；新仓 `drivers/soc/sm8150/ufs/src/sm8150_ufs_backend.c:647-654` 读取 `CAPABILITIES` 但只取 `nutrs`/`nutmrs`，未检查 64 位寻址；`sm8150_ufs_xnu_glue.c:101-114` 用 `IOMallocContiguous()`，物理地址未限定 <4 GiB；`board.toml` 物理 RAM 窗口到 `0x13e000000` 存在 >4G 可能 | `[ ]` **具体潜在缺陷**：按 pinned UFSHCI 规范/旧线索在 backend 初始化加 `dma_pa + size - 1 > 0xffffffff && !(cap & CAP_64AS)` 明确失败（`ENXIO`/backend error）的 host test；不要假设 IOMalloc 总在 <4G。旧线索仅作问题，不复制代码 |
| D3 | `0021/0022/0024` mockfs/ramdisk root | 本仓不使用 mockfs/虚拟 ramdisk root，改用真实 UFS+HFS+ 根卷（`core/0002/0003/0005`）；`-` 明确不适用 | `[-]` 保留旧线索仅说明替代路径；`[x]` 新路径 host tests |
| D4 | `0026-sweet-builtin-hfs`、`0041-sweet-hfs-link-notes`、`0052-sweet-hfs-rename-swap`、`0155-sweet-hfs-inconsistent-sites` | `kernel/setup/10-stage-hfs-source.py` 从 pin `hfs-677.81.4` 解包（不入库）；`core/0002` 注册内置 HFS；`core/0003/0005` root 挂载/flush；旧 HFS daemon/link notes 细节未移植，真机尚未挂载；根卷是工作区旧 iOS 系统 HFS+ 数据（469G userdata），文件系统结构/大小待真机 | `[~]` 主机/CI；`[ ]` 真机只读挂载/读文件/写+flush+回滚；留意 HFS 无 journal，异常断电可能损坏，测试前保留旧 iOS 持久 boot 作为回退，不随意写根卷 |
| D5 | `0029/0031/0034` 与 `boot` 分区/AVB 相关（T-M1-19/20 新仓证据） | 新仓 `boot.toml` 记录 boot 分区 LBA、v0 header、无 AVB footer、独立 vbmeta hash descriptor；device 镜像 v0/append FDT/gzip/64B arm64 header 已由 retry-7/8/9 `fastboot boot` 实测被 ABL 接受至 XNU 入口；未做持久 flash；`artifacts/boots/index.json` 回退 3 个镜像 | `[~]` M1 RAM-only 路径已验证到 boot chain；`[ ]` 持久刷入/AVB/vbmeta 一致性/恢复镜像启动待 L6 用户明确确认与单独任务 |

---

## E. 早期可观测性、显示色标、日志与诊断

| ID | 旧仓线索 | 本仓/pinned 核对 | 状态与下一步 |
| --- | --- | --- | --- |
| E1 | `0010/0012/0011` 早期帧缓冲/控制台、`0256` 等色标、`0047` 持久日志 | 新仓 `drivers/common/early-stage` + `boot/device` + `core/0001`：ABL 连续 splash `0x9c000000` 1080×2340 BGRX8888，阶段色白/黄/青/绿/浅绿/玫瑰/蓝/bringup 色；12×20 故障页记录 boot-chain 异常（`tools/decode-stage-fault.py`）；retry-7 浅绿、retry-8/9 玫瑰已真机验证；`-mstrict-align`+`device_mem.c` 修复 MMU-off 未对齐 fault | `[x]` boot-chain 观测机制；`[~]` retry-10 待验证蓝/后续；`[ ]` 需要区分 XNU 蓝标后 panic（XNU 不使用 boot 故障页），见 B3/E2 |
| E2 | `0042-0044/0048/0049/0051/0053/0054/0066/0067/0080/0105/0144/0145/0152/0172/0195/0224/0228/0277/0282/0295/0308` 等 crash/console/log/trace | 新仓仅实现 `common/kernel-log` ring + UDP 5140 sink（经 USB ECM），以及 boot-chain 早显色/故障页；无 UART 控制台、无完整 crash log/coredump/trace/syserr 子命令、无 persistent console；XNU `bsd_init` 之前日志只能排队到内核 ring，`net_init_run` 前失败无输出 | `[ ]` M1/M2 观测短板：先完成最小早期日志出口（UART/内存落盘/屏幕 panic 摘要，取决于硬件证据）；M2 调试时按根因启用 syserr/恐慌日志，不批量照搬旧诊断补丁 |
| E3 | `0213/0230/0231/0210/0277/0308` 等 fb stats/HUD/bootlog renderer/shot trace | 新仓只有 early-stage 写色；`userland/` 有 `tools` 与 Safari 修复 host 构建；无 iOS framebuffer/IOKit 图形服务，`tools/device` 截图路径不走旧设备；M2 Safari/显示开发需另补 | `[ ]` M2/M3：按显示子系统任务实现 IOMFB/背光/HUD/截图，不在 M1 引入诊断 boot-arg |

---

## F. USB、CDC-ECM、内核日志与网络/SSH

| ID | 旧仓线索 | 本仓/pinned 核对 | 状态与下一步 |
| --- | --- | --- | --- |
| F1 | `0072-0077/0080/0081/0084/0087/0089/0094/0098/0107/0108/0109/0158` USB probe/EP0/ECM/RX/keep GCTL/GUCTL/SMMU/BPF 等 | 新仓 `drivers/soc/sm8150/usb` 可移植核心+PHY/xfer/glue+`ue0` ifnet 桥（T-M1-26/T-M2-17），host tests 全过；XNU `core/0004` 在 `bsd_init` root mount 前启动 USB glue；`kernel/subsystems/usb/manifest.toml` 记录无真机枚举/UDP 5140 证据，PHY 供电轨/GDSC/时钟真实值/运行时 ADT MAC 注入待测；此前 retry-7/8/9 均无 `0525:a4a1`/新 USB | `[ ]` M1 Gate 关键：retry-10 蓝标后先看是否 bringup/bsd_init 启动 USB；缺 USB 时按 B5/B6/D1 先解决更早阻塞；同时复核 GIC SPI 133 polled 事件线程 + PHY rails + `device.lock.toml usb_peer_mac`（manifest 说明目前缺私有值，仅主机配置） |
| F2 | `0077-sweet-usb-live-log`、`0080-sweet-net-trace`、`0105-sweet-log-sync`、`0195`、`0230/0231` | 新仓 `common/kernel-log` ring 仅绑定 UDP 5140；M1-30 前移到 `bsd_init` `net_init_run` 后、root mount 前，但 `arm_init/PE_init` 早期失败仍无输出（同 B3） | `[ ]` 与 B3 合并任务；不能把“日志无输出”误判为 boot 未到 XNU，需结合颜色/摄像头阶段判定 |

---

## G. 显示/GPU/触控/按键/电池/充电/传感器

| ID | 旧仓线索 | 本仓/pinned 核对 | 状态与下一步 |
| --- | --- | --- | --- |
| G1 | `0056/0079/0090/0091/0096/0100/0119-0129/0160/0210-0217/0220/0221/0227/0229/0230-0247/0263-0284/0297-0301/0305-0310` 等 display/MDP/DSI/scanout/backlight | 新仓只有 `protocol/display-panel` 纯逻辑（T-M2-06）与 early-stage ABL splash writer；无 DSI/MDP/背光/扫描内核胶水、面板 ID 实测、完整 init payload；`kernel/subsystems/display/manifest.toml` 明确列为待 M2 胶水；旧仓库大量显示补丁仅作根因/硬件线索 | `[ ]` M2/M3：按显示子系统任务从 pinned mainline/DTS 取证实现最小 DSI/MDP/背光；M1 只用早期色标验证 boot，不要误将旧 display 补丁当作可用实现 |
| G2 | `0180-0189/0261/0214/0217/0234/0236/0237/0251/0278/0279/0280/0281/0283/0305/0310` GPU/Adreno/GMU/HFI/SMMU/扫描 blit | 新仓 `gpu` 子系统 `todo`；`userland` 仅有通用构建框架/工具/Safari 修复，无 Adreno 内核驱动/用户态 TurnipMetal 实现；`drivers` 无 GPU 模块 | `[ ]` M3；这些旧线索用于对照硬件事实风险（SMMU、GMU、IOMMU 导出缺失等），M1/M2 不宣称 GPU 可见 |
| G3 | `0058/0060/0062/0063/0071/0082/0082b/0085/0086/0088/0101/0111-0114/0161/0260` keys/touch/Goodix/Focaltech/edge/irq | 新仓 `protocol/touch-core` 纯逻辑 T-M2-07、`userland/tools/sweettouch` host/CI arm64e 构建；无 GENI I2C/GPIO/pinctrl/固件加载/IRQ/XNU input 胶水；`key` 驱动/GPIO 无真机；`board.toml [touch]` 来源化 DTS 参数；无真机触控证据 | `[ ]` M2：先补 GENI I2C + GPIO+IRQ + 私有 cfg/fw 加载胶水并真机验证，再谈手势/边缘；旧触控“防鬼影/去抖/补丁”仅作现象线索，不复制 |
| G4 | `0092/0095/0130/0200/0201/0219/0223/0225/0226/0244/0248/0262` charger/fuel gauge/battery/RTC | 新仓 `drivers/soc/sm8150/charger-fg`（T-M2-08 portable + host tests）、`platform` SPMI PMIC arbiter/RTC/PON、`board.toml [power]` 来源化 SMB5/FG/RTC/PON；无真机 SMB5/FG/充电/VADC/IMA/IRQ 证据；`platform` manifest 说 RTC/PON 真实寄存器待 T-M1-16 | `[~]` host tests；`[ ]` M1/M2 真机验证（重点：VADC/IRQ 胶水未实现、充电曲线/JEITA/电池 profile/校准未做，留 M4）；旧 0092/0130 电池百分比/battery api 线索需按新驱动重做 |
| G5 | `0242/0243/0245/0246/0249/0251` backlight/RTC 等 | 新仓显示背光未实现；RTC 仅 portable platform 驱动（host）；无 wall clock/时区链路到 iOS 用户态（rootfs 时区覆盖由 runtime 负责） | `[ ]` M2/M3；后续真机 RTC 验证时一并确认时区/墙钟 |

---

## H. 电源、重启、关机、Recovery 与启动控制

| ID | 旧仓线索 | 本仓/pinned 核对 | 状态与下一步 |
| --- | --- | --- | --- |
| H1 | `0137-beryllium-reboot-mode`、`0140-beryllium-reboot-bergamota`、`0304-sweet-reboot-mode-kernel-writable`、`0311-raphael-reboot-pmic-reset`、`0315-raphael-poweroff-pmic-shutdown` | 新仓 `protocol/power-policy` + `soc/sm8150/platform`（SPMI PON/RTC/halt/reboot 计划）+ `cpu` PSCI SYSTEM_RESET/SYSTEM_OFF 回调（T-M1-03/10/24），host tests 过；M1-16 真机尚未到 bringup/bsd_init；无 PMIC 真机复位/关机证据；`core/0001` 不新增 reboot sysctl | `[ ]` M1/M2：真机验证 PON spare/reset type/PS_HOLD/trigger，按用户确认再做（不随意写 flash/PMIC）；旧仓 `halt` 实际重启问题（工作区 12-28 记录）是待复核线索，不能假设旧方式可用 |
| H2 | `0040/0045-iowatchdog`、`0245-beryllium-rtc-wall-clock`、`0248/0249` 充电/背光 | 新仓无 iowatchdog 适配/看门狗验证；平台 RTC 只有 host 测试；系统时间同步依赖 rootfs/platform | `[ ]` M1/M2 真机观察挂起是否触发 watchdog，RTC 读取/设置验证；不要把旧 watchdog 补丁照搬 |
| H3 | 恢复/回退镜像与 risk `fastboot oem lock/fetch` | 用户规则/ADR：持久写入必须确认；保留 backup `备份/raphael-backup-20261225-234843/`（52/52 校验）、`artifacts/boots/index.json` 3 条回滚；retry-10 仅 RAM-only；当前设备 offline 玫瑰 halt；禁止 `oem lock`/`fetch` | `[x]` 主机侧安全流程/rollback 索引；`[ ]` 设备恢复后按单变量 RAM boot；持久 flash/overlay 安装前再确认与校验 |

---

## I. Wi-Fi / 蓝牙 / 音频 / 相机 / 蜂窝 / 传感器

| ID | 旧仓线索 | 本仓/pinned 核对 | 状态与下一步 |
| --- | --- | --- | --- |
| I1 | `0290/0291/0294/0312`、`0103/0104`、`0108/0109`、`0292` 等 Wi-Fi/ath10k/apple80211/DHCP/GIC SPI | 新仓 `wifi` 子系统 `todo`（`docs/SUBSYSTEMS.md`）；`drivers/protocol` 暂无 Wi-Fi 模块；pins 已锁 mainline cfg80211/mac80211 + wpa_supplicant 2.11；无 Wi-Fi 设备真机证据。旧仓记录（工作区）显示 5G 加密关联 Firmware crash、2.4G 可用等只作待复核线索 | `[ ]` M3：按 ADR-0005 从零实现 proto/LinuxKPI/Apple80211 桥；先 2.4G 扫描/关联/DHCP，再处理 5G；不采用旧仓 2.4G hacked driver 代码 |
| I2 | `0104/0117/0118/0124/0125/0128/0132/0133/0136/0239/0314` BT probe/rails/clock/firmware/HCI | 新仓 `bluetooth` 子系统 `todo`；无 H4BC/UART/BT 模块；pins/board 有 WCN3990 UART/PMIC 来源事实 | `[ ]` M3：从零实现 hci-core/H4BC 传输、固件加载与平台电源；M1 不验收 |
| I3 | `0316`（hakios.audio/adsp/sound/speaker 等） | 新仓 `audio` 子系统 `todo`；无 ADSP/音频编解码/路由模块 | `[ ]` M4：按 ADR/board.toml 取证实现 |
| I4 | 旧仓蜂窝/相机/传感器/马达等线索（旧仓大量 beryllium/raphael 辅助源；非全部有 patch 编号） | 新仓 `docs/SUBSYSTEMS.md` 无 camera/cellular/sensors 实现，均后续 | `[ ]` M4：逐子系统从 pinned DTS/驱动取证 |
| I5 | `0058/0059/0061/0068/0119-0123/0156/0159/0297-0301` HID/IOKit/苹果外设身份 | 新仓 M2 rootfs 覆盖层/服务策略主机测试；真机 launchd/Safari/Settings 仅旧工作区经验（不属新仓输入），当前无新仓设备验证 | `[ ]` M2-16：真机验证 IOKit/HID/服务命名/设备可见性；旧补丁只提供失败模式线索 |

---

## J. Rootfs / Runtime Overlay / 用户态组件

| ID | 旧仓线索 | 本仓/pinned 核对 | 状态与下一步 |
| --- | --- | --- | --- |
| J1 | 旧仓手改 rootfs、`stage-*.sh`、`0268/0274/0290/0292/0302/0303/0314/0316` 等 | 新仓 `runtime/overlay.toml` 声明式覆盖（`file-replace`/`symlink`/`service-policy`/`plist-edit`/`firmware-stage`）+ `runtime/build.py` + `install/verify/rollback` 设计；`tools/check` 校验 schema；旧仓 rootfs 覆盖/二进制不导入；`userland/` 有 T-M2-10/11/12/19 源码/CI 产物 | `[~]` 主机测试/CI；`[ ]` 真机 overlay 安装/verify/rollback（T-M2-16）尚未执行，必须当前用户确认后进行；保留备份与回退 |
| J2 | Safari/WebContent NoJIT、launchd/firstboot/health marker、Settings 白屏等旧根因（工作区线索） | 新仓 `userland/safari`、`userland/tools`、`boot/recovery`、`image/recovery`、`runtime` 主机测试已建；真机 rootfs/launchd/早期修复/权限/时区未验证 | `[ ]` M2-16：真机启动到 launchd/SpringBoard/Safari/Settings；关注 HFS 无 journal、容器权限、AMFI、C3/C5/C6；不照搬旧手动修法 |
| J3 | 旧仓 `0046-sweet-iosurface-iomfb`、`0056` fb present、`0260-0284` scanout 等显示/GPU 用户态 | 新仓 rootfs/overlay 构造中，无 IOMFB/IOAccel/Metal 实现；`gpu` 子系统 `todo` | `[ ]` M3/M4；旧仓显示补丁只作硬件经验，新仓需在 M2 后按自研架构重写 |

---

## K. 旧仓补丁分组索引（确认无遗漏类别）

旧仓 264 个 `.patch` 按根因域归并如下；每项均应在上述 A–J 节找到对应核对
状态或后续里程碑，不再逐文件复制内容：

- **0003–0018**：串口/早期帧缓冲、机器/MASTER 配置、UBSan 规避、stub/导出、
  早显色、physmap padding、TTBR0 外控制台、RNG/hmac PRNG、TrustCache 运行时、
  ADT Platform Expert、timer IRQ、boot CPU。
- **0019–0038**：builtin pthread、BearSSL AES/MD5/SHA1/SHA384/SHA512、mockfs/
  virtual ramdisk、AMFI untrusted/no-entitlements/platform-binaries/cs-signed、
  HFS builtin、UFS root device/writes/rw/DMA>4G、unsealed root、AppleKeyStore、
  coredump 关闭。
- **0039–0057**：iowatchdog、HFS link notes、exec/console/crash 日志、devnull
  tee、IOKit trace、crash heap/scan、process sampler、AKS depth、fb present、
  no-ext-resolver、HID events、iPhone identity、keys/touch/display/touch-power、
  goodix、priv work interval、SMP PSCI、crash fault region、console mute、
  surface cached、UFS faster、pid_hibernate、touch edge。
- **0058–0089**：USB probe/EP0/VBUS override/ECM/rx/live-log、display power、
  net trace、USB link state、beryllium board/keys/touch/HID、UFS root trace、
  USB keep GCTL/bitbang/ghost/UTMI/no-soft-reset、vsync copy、scaled display、
  battery FG、cpufreq max、SPMI battery、MDP page flip、surface in-use、SMP 8 core。
- **0090–0114**：canvas ADT、touch IRQ/edge、review fixes、GPU/display/Touch
  board bring-up、WLAN/BT probe、log sync、LS reset、USB bus reset/ECM speed/
  usbfix、network io80211/configd、touch fast-swipe/trace/torn frames。
- **0116–0173**：sandbox extensions、BT rails/UART/clock/firmware/IBs/
  post-NVM/baud/HCI/kctl、topaz sweetsurface/client-values/empty accelerators/
  IOKit quiesce、FB HW scaler/zero-copy/quality、battery capacity、arm64e exec/
  dyld pager、fjcvtzs emulation、syserr/sample/launchd/exec/HFS/sandbox/
  ioSurface/usb-bpf/display/iomfb/API fixes/cpu processor-boot/log while disabled/
  UFS DMA maintenance/selftest/early console.
- **0180–0265**：GPU A630/Adreno bring-up/governor/DCVS/SMMU/SCM、CPUfreq/
  idle steering/boost、charger/SMB5/SPMI/JEITA/Type-C/VADC/early-start/SDP、
  FB stats/direct scanout/cache/HUD/SBO/latch/safety/screenshot/log/crash render/
  GPU gate/console logo/bootlog/chlorophyll/scanout copy/GPU MMIO/page-table/
  AKS key wrap/BT HCI/FB blit/backlight/RTC/scanout stale/charger/GPU resume/
  raphael board keys/touch/GPU/RTC/battery/MDP scanout.
- **0268–0284**：raphael scanout/swapwait/retire/counters/GPU IB/drop unfinished/
  pin live IOVA/drain GPU/shot latch/present one frame late/brightness selector/
  DSI.
- **0290–0316**：Wi-Fi/Hakios files/link extra objects/stage io80211/GIC SPI
  dispatch/SIGILL trace/quarantine/HID framebuffer/iosurface sharedevent/
  HIDParams/UserClient/getService/SHA3-IOAccel-touch/ext-resolver/geoblock/
  sandbox-sentinel/usbctl/reboot-mode/scanout hold/complete/swapsync/
  cpufreq SM8150/fb shot/copy/reboot PMIC/BT files/file sets/Wi-Fi DHCP/
  kauth-noresolver/BT files/BT stage/poweroff/audio files/audio stage。

---

## L. 当前阻断与建议执行顺序

1. **设备恢复（用户操作）**：从玫瑰 halt 长按电源+音量下 10–15 s 重进
   fastboot；不改闪存，保留持久 boot `25b785d2…` 与备份。
2. **retry-10 单次 RAM-only**：使用本仓直通链重建的新镜像（见 `docs/STATUS.md`
   的最新记录）跑一次 `fastboot boot` + 120 s UDP 5140 + 30 fps 摄像头；
   预期白→（浅绿）→玫瑰→蓝；若蓝标出现即证明 B2 布局修复有效并进入 bringup；
   若仍止于玫瑰，按 B1/B2 顺序复核（physmap/start.s/arm_init 早期）。
3. **蓝标后优先排查**（按本清单优先级）：
   - `arm_init`/PE_init/`rtclock`/timer（B4/B5/A3）；
   - bringup `clock-rpmh` → SPMI/RPMh/RTC/PON → CPU PSCI（B5/B6/H1/D1）；
   - UFS/HFS 根挂载（D1/D2/D4）；
   - USB/ECM/UDP 5140（F1）与 8 核 SMP（B6）。
4. **M2 真机前必须补的风险**：AMFI/trustcache/exec/platform（C1/C3/C5）、
   Settings/launchd/sandbox/rootfs overlay（C3/C4/J1/J2）、HFS 写 durability
   （D4）、早期日志（B3/E2）。
5. **后续里程碑**：Wi-Fi/BT（I1/I2）、Display/Touch/GPU/Sensors（G1–G5）、
   充电/音频/相机（G4/I3/I4）、recovery/rollback（H3/J1）。
6. **流程纪律**：每次新失败先记录到本清单对应项（症状→pinned 源/寄存器/颜色
   证据→最小根因修复→host test/CI→单变量 RAM 验证）；不复制旧仓补丁/脚本/
   二进制，不持久刷机除非用户明确确认，不连续盲刷。
