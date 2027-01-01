# T-M1-PRE-07 — `arm_vm_init` MMU/physmap/PTOV 后段几何与前置条件主机模型

- **任务**：`T-M1-PRE-07`（纯主机只读取证 + 双实现模型测试；不改任何代码/补丁/配置/任务卡状态）
- **pinned XNU**：commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`（`xnu-11215.81.4`，与 `pins/xnu.toml [xnu].commit` 一致）。文中 `osfmk/...`、`pexpert/...`、`makedefs/...`、`libkern/...` 行号均指该 pin 的原始文件；仓库内文件路径均指本仓相对路径。
- **只读取证方式**：XNU 上游文件通过 `git --git-dir=<xnu-bare> show <pin>:<path>` 只读读取（`<xnu-bare>` 为主仓 bare 仓占位），未 checkout/fetch/gc，未运行 `tools/xnu-tree`。
- **guard 观测补丁来源（只读）**：`../worktrees/overnight-m1-guard/kernel/patches/xnu-11215.81.4/core/0007-add-overnight-arm-init-checkpoint-bars-for-m1-window.patch`（下称 **guard `core/0007`**，patch 行号按该文件计）。guard 插桩后的 `arm_vm_init.c` 与 `arm_init.c` 行号由本文在**内存中重放 guard `core/0007` hunk 到 pinned 原文**求得（无 fuzz、未写任何文件），下表同时给出上游 pinned 行号锚点以便独立复核。guard worktree 的 `pins/xnu.toml:83,86` 同为 `kernel_config = "RELEASE"`、`machine_config = "RAPHAEL"`。
- **模型与测试**：`tests/test_arm_vm_init_mmu_model.py`（22 项 unittest，闭式模型 vs 逐 L1 槽位/逐 PTOV 分支步进模拟器互验 + `core/0007` 补丁公式解析核对 + 5 个固定输入变异负例，运行约 2.3 s）。

---

## 1. 结论摘要（判决先行）

1. **guard 未含 `T-M1-39` physmap pad，但在 RAPHAEL 本机参数下不会在 PTOV/页表构建阶段溢出 `VM_MIN_KERNEL_ADDRESS` 或因此直接 panic（RELEASE）。**
   - 本机 `real_phys_size = args->memSize = 0xbe000000`（约 2.969 GiB，`board.toml [memory].xnu_owned_size` 暂定值）时，`physmap_l1_entries = 1`，`physmap_base_unslid = VM_MIN - 64 GiB = 0xFFFFFDF000000000`；即使加 `T-M1-39` 的 `0x10000000`（256 MiB）pad，`R + pad + 1 GiB = 0x10E000000 < 64 GiB`，`physmap_l1_entries` 仍为 **1**，**`physmap_base` 预留位置在 guard 与 `main` 上完全相同**。
   - 对全部 **65536** 个合法页对齐 slide（`0` 到 `0x3FFFC000` 步长 `0x4000`），`physmap_end < VM_MIN` 严格成立，且 `ROUND_L1(physmap_end)` **恒等于 `VM_MIN_KERNEL_ADDRESS`（`0xFFFFFE0000000000`）**。`init_ptpages`（`osfmk/arm64/arm_vm_init.c:2017`）只给 L1 槽 `0x7DF`（index 2015，`[0xFFFFFDF000000000, 0xFFFFFE0000000000)`）分配 L2 表，**不触碰** `VM_MIN` 所在的 L1 槽 `0x7E0`（index 2016，内核/low-globals 静态映射所在槽）。与 `VM_MIN` 或内核静态映射重叠概率 = **0/65536（0%）**。
   - `PTOV` 条目数固定为 **2**（`!XNU_MONITOR` 路径，`arm_vm_init.c:1628,1634`），远低于 `PTOV_TABLE_SIZE = 8`（`:369`），`:1517` 表上限 panic 触发概率 **0%**。
   - 无 pad 的实际后果是 **PTOV 窗口边界契约破坏**：PTOV 实际映射末端 `last_va_end` 在 **65504/65536（99.9512%）** 的页对齐 slide 上越过 `physmap_end`，正越界量为 `[0x4000, 0x1FFC000]`（最小 16 KiB，最大 33,538,048 B ≈ 31.984 MiB）；仅 32 个 slide（`slide = k * 0x2000000`，`k = 0..31`）满足 `:1637` 断言等号边界。但：
     - 所有 PTOV 映射末端仍 `< VM_MIN`（最大 `last_va_end = 0xFFFFFDF0FE000000 = VM_MIN - 0xF02000000`，距 `VM_MIN` 约 60.03 GiB），全部落在 `:2017` 已分配 L2 表的那 1 个 L1 槽内，故 `arm_vm_physmap_slide` 的页表写入自身不会遇到空 L1 TTE 或跨槽覆盖；
     - guard 是 `RELEASE`（`pins/xnu.toml:83`，`mach_assert` 关闭，`osfmk/kern/assert.h:155-156` 把 `assert`/`assertf` 展开为 `((void)0)`），`:1637` 断言被裁掉，**不会在 PTOV 阶段 panic**；映射本身指向合法物理页，后继 `b2(7)`、TTBR 切换、`pmap_bootstrap`、L3 循环与色带绘制不依赖 `physmap_end` 与 `last_va_end` 相等；
     - 残留风险是边界不一致：`physmap_end`（及 `:2408` 后写入的 `lowGlo.lgPhysMapEnd`，`osfmk/arm64/lowmem_vectors.c:133-138`）比 `ptov_table` 条目 1 的实际 VA 末端最多小约 32 MiB。`phystokv`/`ml_static_vtop`/`kvtophys` 优先查 `ptov_table` 或用硬件 AT 指令（`osfmk/arm64/machine_routines_asm.s:396-411`），自身翻译一致；但用 `physmap_base..physmap_end` 做窗口判断的消费者（如 `osfmk/arm64/lowmem_vectors.c:137-138` 发布的 `lgPhysMapEnd` 及 `docs/physmap-alignment-analysis.md:410-414` 列出的 `copyio`/`pmap` 检查点）对 RAM 尾部对应的那一小段高 VA 会给出与 `ptov_table` 不一致的范围判断。**风险等级：本机 RELEASE 下 PTOV/页表阶段为低风险（非本轮卡点），窗口契约一致性为中度潜在隐患；若改 DEVELOPMENT/DEBUG（`mach_assert=1`）则升级为 99.9512% 概率在 `b2(6)` 亮后、`b2(7)` 亮前 panic。**
2. **通用外推补充（非本机 `R` 命中，模型新发现）：无 pad 分支在 `l1_entries >= 2`（`real_phys_size + 1 GiB >= 64 GiB`，即 `R >= 63 GiB`）时存在 `ROUND_L1(physmap_end)` 与 PTOV 实际末端跨槽错位风险。**
   - `init_ptpages` 只为 `[physmap_base, ROUND_L1(physmap_end))` 建 L2 表；PTOV 映射写到 `last_va_end`。二者精确等价条件为 **`ptov_l1_slots_covered ⇔ last_va_end <= ROUND_L1(physmap_end)`**（在 `last_va_end > physmap_base` 时）。
   - 当 `l1 >= 2`，`ROUND_L1(physmap_end)` 可能停在某个 `< VM_MIN` 的中间 64 GiB 槽边界；若 `last_va_end` 越过该边界（无 pad 时正越界最大 `ARM_TT_TWIG_SIZE - PAGE_SIZE = 0x1FFC000`），`last_va_end` 尾部进入**尚未建 L2 表的下一个保留 L1 槽**，`arm_kva_to_tte`（`arm_vm_init.c:895-901`）经 `L2_TABLE_VA`（`proc_reg.h:1314`）调用 `phystokv(0)`，在 `arm_vm_init.c:387-390` 触发 `panic("phystokv: illegal PA: ...")`。
   - 固定反例（模型全量枚举）：`R = 0xFC0004000`（63 GiB + 16 KiB，`l1 = 2`）时，guard 无 pad 分支在 **2047/65536（3.1235%）** 个 slide（精确连续区间 `slide ∈ [0x3E004000, 0x3FFFC000]` 步长 `0x4000`）命中；具体 `slide = 0x3E004000` 时 `physmap_end = 0xFFFFDEEFFE008000`、`ROUND_L1(physmap_end) = 0xFFFFFDF000000000`、`last_va_end = 0xFFFFFDF000004000`（越过 `ROUND_L1` 一个 16 KiB 页到 L1 index 2015，而 `covered_l1_slots` 最大只到 2014）。`with_pad=True`（`T-M1-39`）对同一 `R` 全量 65536 slide 命中数为 **0**。本机 `R = 0xbe000000`（`l1 = 1`）距 `R = 63 GiB` 阈值差约 60 GiB，永不进入此分支。
3. **`early_random()` 之后后段的真正卡点不在 physmap pad，而在以下门控（详见 §4 与 §5 色带表）**：
   - `b2(1)` 在 `:1903` 的 `early_random()` 之后，因此 `b2(0)` 亮、`b2(1)` 不亮只能定位于 `early_random()` 本身或 `:1863-1902` 赋值段（后者为纯算术赋值与 `ARM_LARGE_MEMORY` 下不编译的 `:1890` panic，基本可排除）——与主线已知 `T-M1-42`（`random-seed`）一致。
   - 一旦跨过 `early_random`，本机 RAPHAEL 参数下 **`b2(2)` 到 `b2(7)` 全部低 VA 检查点均具备映射与页表前置条件**，预期依次点亮（除非真机 DT/`boot_args` 与暂定几何不符触发裸 `panic`，见 §4.3–§4.6 的具体非 `assert` panic 分支）。
   - `b2(7)`（在 `:2179` `arm_vm_physmap_init` 之后、`:2180` TTBR1 切换之前）之后，`:2180` 切 `TTBR1_EL1` 到 `cpu_ttep`、`:2184` 把 `TTBR0_EL1` 切到 `invalid_ttep`（全零无效页），**低 VA `0x9c000000` 立即不可用**。此后只有 `ml_io_map` 可用，而它必须等到 `pmap_bootstrap`（`:2283`）设好 `kernel_pmap->tte`/`virtual_space_start` 且 `:2302-2333` L3 循环建好 L3 页表后才可用（guard 从 `b1(2)` 才开始调用 `ml_io_map`，满足该顺序）。
   - `b1(5)` 与 `band0 idx5`（`bar_io(5)`，`guard arm_init.c:676` 紧随 `arm_vm_init` 返回之后）之间代码极少（`enable_preemption()` 与函数尾声、相邻的 `bar_io(5)` 调用），若 `b1(5)` 亮而 `band0 idx5` 灭，定位窗口非常窄（见 §5.2 两种判据与最小下一步区分建议）。
4. **最小处置建议一句话**：下一轮主线优先验证 `T-M1-42`（`random-seed`）让真机跨过 `early_random` 并按 §5 色带表观测；guard 观测分支**不必为了 physmap pad 单独阻塞验证**（本机 RELEASE 下 pad 缺失不在 `arm_vm_init` 内引发 panic），但若需要让观测内核与 `main` 几何严格一致或切到 `mach_assert` 构建，**正式修复优先**——把 `main` 已落地的 `core/0007-reserve-physmap-twig-alignment-padding-in-l1-range.patch` 干净重编号为 guard 的 `core/0008`（或 cherry-pick 其补丁提交）合入观测分支，优于临时固定 `physmap_slide = 0`（后者只消除 `:1637` 越界断言且掩盖 slide 变量，属于偏离上游语义的临时诊断开关，不宜长期使用）。

---

## 2. 取证范围与补丁影响核对

### 2.1 补丁系列核对

`kernel/patches/xnu-11215.81.4/series:1-10`（非空行 8 个）包含 `link/0001` 与 `core/0001..0007`（其中 `core/0007` 是 `reserve-physmap-twig-alignment-padding`）；guard 的 8 个补丁是 `link/0001`、`core/0001..0006` 和插桩 `core/0007`（`checkpoint-bars`），不含 `main` 的 physmap pad 补丁。

逐一检查各补丁的 `diff --git` 目标与 `arm_vm_init` 相关文件：

| 补丁 | 触及的关键目标文件 | 对 `arm_vm_init` 后段/宏的影响 |
| --- | --- | --- |
| `link/0001` | `makedefs/MakeInc.kernel` | 仅外部模块 object 链接 hook，不改页表/宏 |
| `core/0001` | 新增 `config/MASTER.arm64.raphael`；改 `makedefs/MakeInc.def`；改 `osfmk/arm/arm_init.c`（在 `arm_vm_init(xmaxmem, args)` 调用前后加 bring-up/早期标记，见 `core/0001:482,490`）；改 `osfmk/arm/pmap/pmap.c`（仅 `:871` 函数声明与 `:12183` 附近 `PMAP_CS` 条件编译包裹，不改 `pmap_bootstrap`/`pmap_map_bd` 行号或函数体）；新增 `generic_arm64_support.c`、`sart.h`、`uat.h`；改 `osfmk/arm64/proc_reg.h`（仅新增 RAPHAEL `MMU_CLINE`/`MMU_I_CLINE` 分支，`core/0001:656-674`）；新增 `RAPHAEL.h`；改 `board_config.h` 增 RAPHAEL 分支；改 `osfmk/conf/files.arm64` | **不修改 `osfmk/arm64/arm_vm_init.c`**。提供 16K 页、RAPHAEL 配置、`ml_enable_monitor`/`sart_bootstrap`/`uat_bootstrap` 空桩、`files.arm64` 移除 Apple AMCC/KTRR 源（`core/0001:730-755`）并把 `osfmk/arm/pmap/pmap.c` 等源码以 `optional nos_arm_pmap` 纳入编译（pinned `osfmk/conf/files.arm64:9-14`，`MASTER.arm64.raphael` 定义 `nos_arm_pmap`），故 RAPHAEL 编译的是**开源 `osfmk/arm/pmap/pmap.c`** 而非 `sptm/pmap` 或 KDK 二进制 |
| `core/0002` | `config/MASTER`（仅新增 `options RAPHAEL_HFS`）、`config/MASTER.arm64.MacOSX`、HFS/`bsd_init.c` 等 | 不引入 `XNU_MONITOR`/`KASAN`/`mach_assert` 到 RAPHAEL `RELEASE` |
| `core/0003`～`0006` | `bsd/kern/bsd_init.c`、`bsd/dev/raphael_ufs_root.c`、`bsd/vfs/vfs_subr.c`、`bsd/kern/kern_mib.c` 等 | 均为 `bsd_init` 及以后阶段，不触及 `arm_vm_init`、PTOV、`pmap_bootstrap` 或 `xmaxmem` |
| `main` 的 `core/0007`（guard 无） | `osfmk/arm64/arm_vm_init.c`（唯一目标文件） | 在 `!XNU_MONITOR` 下定义 `physmap_align_pad = PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE`，同时加到 `physmap_l1_entries` 分子和 `physmap_end`（patch 行 24、28、37）；`static_memory_end` 不变 |

因此 pinned `arm_vm_init.c`、`lowmem_vectors.c`、`io_map.c`、`machine_routines_asm.s`、`arm_vm_init.h` 的行号在本仓 `core/0001..0006` 与 guard（除 `core/0007` 插入的纯画色行外）**内容均未改变**。guard 插桩只插入 `raphael_arm_vm_bar_*` 调用和顶部 `extern` 声明/辅助函数，不改任何业务语句顺序（guard `core/0007` Subject 亦声明 `Iteration 5 instrumentation (no behavior change)`）。

---

## 3. Q1：RAPHAEL 实际宏与参数取值表

### 3.1 宏与门控取值

| 符号/配置 | RAPHAEL 有效值 | 证据（文件+行号/小节键）与说明 |
| --- | --- | --- |
| `__ARM_16K_PG__` / `__ARM64_PMAP_SUBPAGE_L1__` | `1` / 未定义 | `core/0001` 新增 `pexpert/pexpert/arm64/RAPHAEL.h:50-51`（patch 行 823-824）；`board_config.h:240-257`（`core/0001:853-870`）RAPHAEL 块包含该头 |
| `ARM_PGSHIFT` / `ARM_PGBYTES` / `ARM_PGMASK` | `14` / `0x4000` / `0x3FFF` | `osfmk/arm64/proc_reg.h:1233-1239`（`#ifdef __ARM_16K_PG__` 分支） |
| `PAGE_SHIFT` / `PAGE_SIZE` / `PAGE_MASK` | `14` / `0x4000` / `0x3FFF` | `osfmk/mach/arm/vm_param.h:67-73`（`KERNEL_PRIVATE && __ARM_16K_PG__`）；`arm_init.c:416-429` 对 `args->memSize > 1 GiB` 选 `PAGE_MAX_SHIFT`，本机 `memSize` 约 2.97 GiB > 1 GiB，`PAGE_MAX_SHIFT` 同为 14 |
| `ARM_TT_L1_SIZE` / `ARM_TT_L1_SHIFT` / `ARM_TT_L1_OFFMASK` | `0x1000000000`（64 GiB）/ `36` / `0xFFFFFFFFF` | `proc_reg.h:1282-1284,1380-1381`（16K L1 选择） |
| `ARM_TT_L1_INDEX_MASK` / `T1SZ_BOOT` / `T0SZ_BOOT` | `0x00007FF000000000` / `17` / `17` | `proc_reg.h:1288-1289`（`__ARM64_PMAP_SUBPAGE_L1__` 为假取 11 位掩码）；`proc_reg.h:979-981,996-999`（`APPLE_ARM64_ARCH_FAMILY` 未定义，`RAPHAEL.h` 未定义它，走 `T1SZ_BOOT = 17`）-> 每 TTBR 根表 2048 项，TTBR1 起始 `0xFFFF800000000000`（128 TiB 空间），`kernel_pmap->min = 0xFFFF800000000000`（`pmap.c:2258`） |
| `ARM_TT_TWIG_SIZE` / `ARM_TT_TWIG_OFFMASK` | `0x02000000`（32 MiB）/ `0x1FFFFFF` | `proc_reg.h:1332-1333,1436-1437`（`ARM_16K_TT_L2_SIZE`/`L2_OFFMASK`），`ARM_TT_TWIG_SIZE` = `ARM_TT_L2_SIZE`（同页定义区及 `arm_vm_init.c:1510` `ROUND_TWIG` 用法） |
| `PTOV_TABLE_SIZE` | `8` | `arm_vm_init.c:369`；`temp_ptov_table[PTOV_TABLE_SIZE]` 在 `:1553,1624` |
| `ARM_LARGE_MEMORY` | `1`（`-DARM_LARGE_MEMORY=1`） | `makedefs/MakeInc.def:349` 默认 `-UARM_LARGE_MEMORY`，`:353-358` 当 `PLATFORM` 匹配 `MacOSX` 时设为 `-DARM_LARGE_MEMORY=1` 且 `ARM64_LINK_ADDR=0xfffffe0007004000`，`:361-363` 加入 `CFLAGS_ARM64`；`makedefs/MakeInc.cmd:146-150` 由 `SDKROOT` 平台路径解析 `PLATFORM`（`SDKROOT=macosx` 得到 `MacOSX`，仓内 `docs/physmap-alignment-analysis.md:88` 已核对固定构建脚本 `SDKROOT=macosx` 与 CI `MACHINE_CONFIG=RAPHAEL`，`.github/workflows/kernel.yml:40`）。`MACHINE_FLAGS_ARM64_RAPHAEL`（`core/0001:408`）只加 `-DARM64_BOARD_CONFIG_RAPHAEL -mcpu=cortex-a76 -D__ARM_ARCH_8_2__=1 -fno-ptrauth-*`，不改 `PLATFORM`。**证据边界**：若外部构建显式传 `PLATFORM != MacOSX` 或改 `SDKROOT`，则 `ARM_LARGE_MEMORY` 可能未定义（见 §3.3 分支覆盖）。本机 `kernel_text` 链接地址与 `gVirtBase` 布局（`boot/device/README.md:534`）本身即依赖 `ARM_LARGE_MEMORY=1` |
| `XNU_MONITOR` | 未定义（`#if XNU_MONITOR` 取 0） | `board_config.h` 只在 Apple SoC（T6000 等）分支定义 `XNU_MONITOR`；RAPHAEL 块 `board_config.h:240-257` 与 `RAPHAEL.h:45-57` 均不定义；`RAPHAEL.h` 定义 `NO_MONITOR=1`（`core/0001:819`），`core/0001` 新增空 `ml_enable_monitor` 桩（`core/0001:596-600`）正是为无 PPL monitor 链接补齐符号 |
| `__ARM_KERNEL_PROTECT__` | 未定义（`#if` 取 0） | 上游全树无 `#define __ARM_KERNEL_PROTECT__`，`proc_reg.h`/`pmap.h` 仅 `#if` 使用；`MACHINE_FLAGS_ARM64_RAPHAEL`（`core/0001:408`）与 `MASTER.arm64.raphael` 均未注入 `-D__ARM_KERNEL_PROTECT__`；`core/0001` 补丁文本不含该宏的 `-D`。**证据边界**：若外部编译参数额外注入 `-D__ARM_KERNEL_PROTECT__=1`（仓内无此配置），则 `:2021-2024` `arm_vm_expand_kernel_el0_mappings()` 会编译执行，`set_mmu_ttb`（`machine_routines_asm.s:294-296`）会置 TTBR0 ASID 最低位，`arm_set_user_tbi`（`:1785`）会跳过。本模型/分析主路径取 0 |
| `KERNEL_INTEGRITY_KTRR` / `KERNEL_INTEGRITY_CTRR` | 均未定义 | 上游唯一 `#define` 在 `pexpert/pexpert/arm64/apple_arm64_common.h:48-57`（依赖 `HAS_CTRR3`/`HAS_CTRR`/`HAS_KTRR`）；`RAPHAEL.h` 注释明确不继承 `apple_arm64_common.h`（`core/0001:779-782`），`board_config.h` RAPHAEL 块也不含 `apple_arm64_common.h`；`core/0001` 删去 AMCC/CTRR 源并注释“RAPHAEL bare metal has no KTRR/CTRR”（`core/0001:738-741`）。注意 `MASTER.arm64.raphael` 虽有 `options CONFIG_KERNEL_INTEGRITY`（`core/0001:222`），但它**不**定义 `KERNEL_INTEGRITY_KTRR/CTRR`。**直接后果**：`alloc_ptpage` 的 `:460-462` 强制 `map_static = FALSE`；`arm_replace_identity_map`（`:1978-1980`）不编译；`set_mmu_ttb_alternate` 走 `msr TTBR1_EL1`（`machine_routines_asm.s:279`）而非 `pinst_set_ttbr1` |
| `KASAN` | `0` | `MASTER.arm64.raphael` 中 `config_kasan` 只在 `VM_KASAN` 列表，`KERNEL_RELEASE`/`VM_RELEASE = [ VM_BASE ]`/`RELEASE` 均不含它（`core/0001:135,193,195,201`）；`arm_vm_init.c:1868` 取 `real_phys_size = args->memSize`，`:1999` 取 `real_avail_end = avail_end` |
| `MACH_ASSERT` / `assert` / `assertf` | CI `RELEASE` 下为 `0` / 空操作 | `pins/xnu.toml [config].kernel_config = "RELEASE"`（`pins/xnu.toml:83`），guard 同值（guard `pins/xnu.toml:83`）；`MASTER.arm64.raphael` 的 `KERNEL_RELEASE = [ KERNEL_BASE ]`（patch 后 `:32`）不含 `mach_assert`，`mach_assert` 只在 `KERNEL_DEV`/`KERNEL_DEBUG`（`:33-34`）；`osfmk/kern/assert.h:94-98`（`MACH_ASSERT` 开启时）与 `:153-156`（关闭时 `assert` 和 `assertf` 均为 `((void)0)`）。**裸 `panic(...)` 不受 `MACH_ASSERT` 影响，RELEASE 下照样执行** |
| `VM_MIN_KERNEL_ADDRESS` / `LOW_GLOBAL_BASE_ADDRESS` | `0xFFFFFE0000000000`（-2 TiB） | `osfmk/mach/arm/vm_param.h:206,220-223`（`0ULL - TiB(2)`）；`osfmk/arm/pmap/pmap.h:234-235`（`ARM_LARGE_MEMORY` 下等于同一值） |
| `VM_MAX_KERNEL_ADDRESS` | `0xFFFFFE8FFFFFFFFF`（`VM_MIN + 576 GiB - 1`，含端点的最大值宏） | `vm_param.h:226`：`VM_MIN + GiB(64) + GiB(512) - 1`（64 GiB + 512 GiB = 576 GiB，`0x90_0000_0000`）；对应 L1 slot index 最大为 `0x7E8`（2024） |
| `VM_MIN_KERNEL_AND_KEXT_ADDRESS` / `KERNEL_PMAP_HEAP_RANGE_START` | `0xFFFFFE0000000000` / `0xFFFFFE1000000000` | `vm_param.h:266`（`= VM_MIN_KERNEL_ADDRESS`）；`pmap.h:253`（`ARM_LARGE_MEMORY` 下无论是否 KTRR 均为 `VM_MIN_KERNEL_AND_KEXT_ADDRESS + ARM_TT_L1_SIZE`）= `VM_MIN + 64 GiB`，L1 index `0x7E1`（2017） |
| `CPUWINDOWS_BASE_MASK` / `PE_EARLY_BOOT_VA` | `0xFFFFFFFFFFD00000` / `CDBG_MEM` | `osfmk/arm/cpu_data_internal.h:65`；`pexpert/pexpert/arm64/boot.h:77,79`（`CDBG_MEM = round_page(sizeof(dbg_registry_t))`，`dbg_registry_t` 为 `pexpert/pexpert/arm/consistent_debug.h:117` 的小结构体，页对齐后量级为 KiB 级，远小于 32 MiB） |
| `ARM64_PHYSMAP_SLIDE_RANGE` / `ARM64_PHYSMAP_SLIDE_MASK` | `0x40000000`（1 GiB）/ `0x3FFFFFFF` | `arm_vm_init.c:1844-1845`；`:1903` `physmap_slide = early_random() & 0x3FFFFFFF & ~0x3FFF`，取值集合 `{0, 0x4000, ..., 0x3FFFC000}`，共 `2^30 / 2^14 = 65536` 个 |
| `BOOTSTRAP_TABLE_SIZE`（DEVELOPMENT/DEBUG 检查） | `ARM_PGBYTES * 34 = 0x88000`（544 KiB） | `pmap.h:117`（`ARM_LARGE_MEMORY` 分支，`:112-120`）；`:1953-1963` 的 `#if DEVELOPMENT || DEBUG` sanity panic 在 `RELEASE` 不编译 |

### 3.2 `xmaxmem`、`args->memSize`、`memSizeActual` 的来源与数值

**`arm_init` 传给 `arm_vm_init` 的第一个参数（`memory_size`）**：
- pinned `osfmk/arm/arm_init.c:496-502`：
  - 若 `PE_parse_boot_argn("maxmem", &maxmem, ...)` 命中：`xmaxmem = (uint64_t)maxmem * (1024*1024)`；
  - 否则若 `PE_get_default("hw.memsize", &memsize, ...)` 命中：`xmaxmem = memsize`（注意 `memsize` 是 `uint32_t`，`:357`）；
  - 否则：`xmaxmem = 0`。
- 随后 `arm_init.c:566` 调用 `arm_vm_init(xmaxmem, args)`；本仓 `core/0001:482` 保持同一调用签名与参数（guard `arm_init.c:675` 也调 `arm_vm_init(xmaxmem, args)`）。
- 本仓 profiles 均无 `maxmem`：`boards/profiles/daily.toml:6`、`debug.toml:6` 的 `bootargs = []`，`recovery.toml` 仅 `["raphael_recovery"]`。`hw.memsize` 是否由 ADT `/defaults` 或 boot-arg 提供在仓内未见注入点（标 open-item）。三种取值对几何的影响见 `arm_vm_init.c:1883-1888`：
  - `xmaxmem == 0` 或 `xmaxmem >= mem_size`（`mem_size` 初值见下）时：`mem_size` **保持不变**，仅 `max_mem_actual` 取 `mem_actual`；
  - 仅当 `0 < xmaxmem < mem_size` 时才把 `mem_size` 缩到 `memory_size`。即便缩小，`physmap_l1_entries` 与 `physmap_end` 用的是 **`real_phys_size`（`args->memSize`）而非 `mem_size`**（`:1896,1922`），故只可能让 `len1 = real_avail_end - top` 变小、PTOV 越界余量更宽松，不会加重 PTOV 越界；但 `mem_size` 缩小会让 `:2293` 的 `mem_segments` 与 L3 循环跨度变小（对 `ml_io_map` 窗口余量影响很小，见 §4.7）。

**`boot_args` 字段赋值链与数值**（任务卡点名的 `boot/device/layout.py` 负责生成打包计划与设备头字段，C 结构体 `boot_args` 字段在 `boot/darwin/src/darwin_xnu.c` 写入）：

1. `boards/raphael/board.toml`：
   - `[memory]`（`:50`）：`xnu_owned_size = "0xbe000000"`（`:55`），`[memory.sources].xnu_owned_size = "spec:docs/ARCHITECTURE.md#A.1"`（`:59`，注释明确为暂定基线、待真机复测）；`physical_ram = "bootloader-reported"`（`:52`）。
   - `[boot]`（`:103`）：`dram_base = "0x80000000"`（`:128`）。
2. `boot/device/layout.py`：
   - `:295-316` 从 board TOML 解析 `xnu_owned_size` 与 `[boot].dram_base` 到 `BoardBootFacts`；
   - `plan_layout` 入参 `xnu_virt_base`、`xnu_top_of_kernel_data`、`xnu_mem_size`、`xnu_mem_size_actual`（签名 `:582-585`）在 `:612-619` 做整数检查，在 `:640-653` 校验 `phys_base = facts.dram_base`（`:640`）、`xnu_top_of_kernel_data` 位于 `[phys_base, phys_base + xnu_mem_size]` 且页对齐；
   - 在 `:822-826` 写入 `LayoutPlan` 的 `xnu_virt_base`、`xnu_phys_base = phys_base`、`xnu_mem_size`、`xnu_mem_size_actual`、`xnu_top_of_kernel_data` 字段（并在 `:773-784` 生成 `MEMORY_USABLE` 区间）。
3. `boot/integrate.py`：
   - `:3147-3167` 解析 `--xnu-virt-base`、`--xnu-top-of-kernel-data`、`--xnu-mem-size`、`--xnu-mem-size-actual`：`xnu_mem_size` 未显式传参时默认取 `facts.xnu_owned_size`（`:3161` = `0xbe000000`），`xnu_mem_size_actual` 默认 **`0`**（`:3165-3167`）；`--xnu-virt-base` 与 `--xnu-top-of-kernel-data` 为必传（`tools/build:860-878` 暴露 CLI 选项），retry-10 记录布局为 `xnu_virt_base = 0xfffffe0006000000`、`kernel_base = 0x81004000`、`topOfKernelData = 0x81d5c000`（`boot/device/README.md:534`）；
   - `:3358-3361` 传给 `plan_layout`，`:3438-3442` 与 `boot/integrate.py:2731-2735` 用于后续 `darwin` 参数与 device header。
4. `boot/darwin/src/darwin_xnu.c`：
   - `:67-84` 先校验 `mem_size != 0`、地址加法不溢出、`mem_size_actual` 为 0 或 `>= mem_size`；
   - `:149-157` 赋值 `boot_args.physBase = params->phys_base`（`:149`）、`boot_args.virtBase`（`:148`）、`boot_args.memSize = params->mem_size`（`:150`）、`boot_args.topOfKernelData`（`:151`）、`boot_args.memSizeActual = params->mem_size_actual`（`:157`）；`darwin_xnu_zero` 清零整个结构体且不写 `Video` 字段，故 `Video.v_height = Video.v_rowBytes = 0`（`boot/darwin/tests/test_darwin.c:1663,1665` 断言验证）。
5. pinned `start.s` 只调整局部寄存器 `x22/x23/x24` 以建立 bootstrap 页表（`start.s:585-589`），全文件存储指令只写页表项，**不回写 `boot_args` 的 `virtBase`/`physBase`/`memSize`**。
6. `arm_vm_init` 入口读取（`arm_vm_init.c:1863-1888`）：
   - `gVirtBase = args->virtBase = 0xFFFFFE0006000000`，`gPhysBase = args->physBase = 0x80000000`；
   - `real_phys_size = args->memSize = 0xBE000000`（KASAN=0）；
   - `mem_size = ((gPhysBase + args->memSize) & ~PAGE_MASK) - gPhysBase = 0xBE000000`（页对齐时无 round-down 损失）；
   - `mem_actual = args->memSizeActual ? args->memSizeActual : mem_size = mem_size`（`memSizeActual=0` 走 fallback，`:1881`），`mem_actual` 只影响 `max_mem_actual`（`:1887`），不影响 physmap/PTOV 几何。

**open-item**：真机本轮 RAM 启动实际 `args->memSize` 是否恰为 `0xbe000000`、`topOfKernelData` 是否恰为 `0x81d5c000`、`__PRELINK_TEXT` vmsize 是否仍为 0（决定 `segLOWEST == segTEXTB`）未在本卡真机复测；guard 本轮卡在 `early_random()` 内尚未越过 `b2(1)`，无法从现有色带反推出 `physmap_slide` 值。

### 3.3 非 RAPHAEL 默认分支简要核对（用于说明分支敏感性）

- **`XNU_MONITOR = 1`（`arm_vm_init.c:1908-1916,1544-1617`，RAPHAEL 不编译）**：`physmap_base` 加 slide 后还要 `ROUND_TWIG(physmap_base)`（`:1909`，最多再向上对齐 `32 MiB - 16 KiB`）；`physmap_end = physmap_base + real_phys_size`（`:1915`）；`static_memory_end` 在 `ARM_LARGE_MEMORY` 下仍为 `phystokv(topOfKernelData)`（`:1911`），随后 `dynamic_memory_begin` 还要加上 `PPL_STACK_REGION_SIZE`（`:1936-1938`）。其 `arm_vm_physmap_init`（`:1551-1617`）对所有条目传 `granule = 0`（无 block twig 对齐 padding，`:1562-1606`），所以 `physmap_end` 不含 twig pad 在该分支没有 block 对齐增量来源；但条目调用数为 7～9 条（`:1562,1567,1569,1572,1587,1591,1596,1599,1605` 取决于 KTRR/`keep_linkedit`/`segSizePLKLINKEDIT`），超过 8 条会触发 `:1517` `PTOV table limit exceeded` panic。该分支模型只对窗口/L1 几何做了双实现核对，不对其 Apple 专有构建行为下结论。
- **`!XNU_MONITOR && ARM_LARGE_MEMORY`（RAPHAEL 实际路径，`:1919-1922`）**：`static_memory_end = phystokv(topOfKernelData)`，上游 `physmap_end = physmap_base + real_phys_size`（无 pad，缺的就是这里）；`T-M1-39` 改为 `+ physmap_align_pad` 并把 pad 同步进 `physmap_l1_entries` 分子。
- **若 `ARM_LARGE_MEMORY` 未定义（仅证据边界分支说明，非本机构建预期）**：`physmap_base = phystokv(topOfKernelData)`（`:1899`），`VM_MIN_KERNEL_ADDRESS = 0xFFFFFFE000000000`（无 KTRR/CTRR，`vm_param.h:250`），`physmap_end` 走 `:1925` 本来就带 `PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE` padding，`dynamic_memory_begin = static_memory_end` 后再走 `:2163` 到 `VM_MAX_KERNEL_ADDRESS` 的 `init_ptpages`；这与 RAPHAEL 低 physmap aperture 几何完全不同，但本仓 CI/链接地址均按 `ARM_LARGE_MEMORY=1` 固定。

---

## 4. Q2 + Q3 上：physmap/L1 几何推导与 `b2(2)` 后各里程碑分析

### 4.1 关键 VA 地图（RAPHAEL `ARM_LARGE_MEMORY=1`，`T1SZ_BOOT=17`）

| VA 区间 / 点 | 数值 | L1 slot index（`(va & 0x7FF000000000)>>36`） | 用途与来源 |
| --- | --- | --- | --- |
| `VM_MIN - 64 GiB`（`physmap_base_unslid` 在 `l1=1` 时） | `0xFFFFFDF000000000` | `2015`（`0x7DF`） | `l1=1` 时 physmap 预留的唯一 L1 槽起点（`:1896-1897`） |
| 最大滑移后 `physmap_base` | `0xFFFFFDF03FFFC000` | `2015` | `pb0 + (S - P)`（slide 始终 `< 1 GiB << 64 GiB`，不会跨出该 L1 槽） |
| 最大无 pad `physmap_end` | `0xFFFFFDF0FDFFC000` | `2015` | `max(pb) + 0xbe000000`，距 `VM_MIN` 还有 `0x02004000`（32 MiB + 16 KiB） |
| 无 pad 最大 PTOV `last_va_end` | `0xFFFFFDF0FE000000` | `2015` | 距 `VM_MIN` 尚差 `0xF02000000`（60.03 GiB） |
| `VM_MIN_KERNEL_ADDRESS` / `LOW_GLOBAL_BASE_ADDRESS` | `0xFFFFFE0000000000` | `2016`（`0x7E0`） | low-globals 基址与内核高 VA 起点（`pmap.h:235`、`vm_param.h:223`）；guard `ROUND_L1(physmap_end)` 恒等于此值但 `init_ptpages` 循环条件 `start < end`（`:1826`）不含 `end` |
| `gVirtBase`（`args->virtBase`） | `0xFFFFFE0006000000` | `2016` | 内核静态 KVA 起点（与 `LOW_GLOBAL_BASE_ADDRESS` 同一 L1 槽 `0x7E0`！这保证 `:2140-2145` 读到的 `*cpu_l1_tte` 非空） |
| `segLOWEST`（= kernel `__TEXT` vmaddr） | `0xFFFFFE0007004000` | `2016` | `MakeInc.def:354` `ARM64_LINK_ADDR`，`arm_vm_prot_init` 在 `segSizePRELINKTEXT=0` 时取 `segTEXTB`（`:1267-1283`） |
| `static_memory_end` = `dynamic_memory_begin`（PTOV 建立前取值） | `0xFFFFFE0007D5C000` | `2016` | `phystokv(0x81D5C000) = 0x81D5C000 - 0x80000000 + 0xFFFFFE0006000000`（`:1921,1933`） |
| `ROUND_TWIG(dynamic_memory_begin)`（`:2255` 后，`pmap_bootstrap` 的 `vstart`） | `0xFFFFFE0008000000` | `2016` | 向上对齐到 32 MiB；同时是 L3 循环起点 `va_l1`（`:2295`）和 `virtual_space_start` 初值（`pmap.c:2356`） |
| `KERNEL_PMAP_HEAP_RANGE_START` | `0xFFFFFE1000000000`（`VM_MIN + 64 GiB`） | `2017`（`0x7E1`） | `:2350` `init_ptpages` 起点 |
| `VM_MAX_KERNEL_ADDRESS` | `0xFFFFFE8FFFFFFFFF` | `2024`（`0x7E8`） | `:2350` `init_ptpages` 的 `end` 参数；覆盖 L1 index `2017..2024`（8 个槽） |

由图可见 physmap aperture（L1 槽 2015）与内核静态映射/low-globals/`static_memory_end`（L1 槽 2016）在虚拟地址上完全分离；二者之间唯一的连接点是 `ROUND_L1(physmap_end)` 在数值上等于槽 2016 的起始地址 `VM_MIN`，而 `init_ptpages` 是半开区间步进（`:1826` `while (start < end)`），所以**不会为槽 2016 分配新的 L2 表，更不会覆盖槽 2016 已有的 L1 TTE**（即使 `*l1_tte` 非空，`init_ptpages` 也会跳过分配只步进，`:1827`）。

### 4.2 `physmap` 数值表（本机 `R = 0xbe000000`、`G = 0xD58000`，guard 无 pad 全量枚举结果）

记 `G = (topOfKernelData - gPhysBase) - round_page(segLOWEST - gVirtBase) = 0x1D5C000 - 0x1004000 = 0xD58000`（13.34375 MiB < 32 MiB，`q = G // TWIG = 0`）。`last_va_end - physmap_end = pad0 - q*T - r = pad0`（因 `r = 0`），其中 `pad0 = (gPhysBase - physmap_base) mod 32 MiB`（推导见 `docs/physmap-alignment-analysis.md:276-305`，本卡不重复照抄其测试，只在多槽与后段模型中交叉验证）。

| 代表 slide | `physmap_base` | guard `physmap_end` | `ROUND_L1(physmap_end)` | guard `last_va_end` | `last_va_end - physmap_end` | `:1637` 断言 | 距离 `VM_MIN` 余量（`VM_MIN - last_va_end`） | `main` 带 pad `physmap_end`（同 slot 1） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `0x0`（安全等号例，典型 32 个安全点之一） | `0xFFFFFDF000000000` | `0xFFFFFDF0BE000000` | `0xFFFFFE0000000000` | `0xFFFFFDF0BE000000` | `0` | 成立（余量 0） | `0xF42000000` | `0xFFFFFDF0CE000000` |
| `0x4000`（最小非零页 slide，风险例） | `0xFFFFFDF000004000` | `0xFFFFFDF0BE004000` | `0xFFFFFE0000000000` | `0xFFFFFDF0C0000000` | `0x1FFC000`（最大越界） | **不成立** | `0xF40000000` | `0xFFFFFDF0CE004000` |
| `0x2000000`（32 MiB twig 整数倍） | `0xFFFFFDF002000000` | `0xFFFFFDF0C0000000` | `0xFFFFFE0000000000` | `0xFFFFFDF0C0000000` | `0` | 成立（余量 0） | `0xF40000000` | `0xFFFFFDF0D0000000` |
| `0x1FFC000`（最大正越界 slide 之一，余量 1 页例） | `0xFFFFFDF001FFC000` | `0xFFFFFDF0BFFFC000` | `0xFFFFFE0000000000` | `0xFFFFFDF0C0000000` | `0x4000`（最小正越界） | **不成立** | `0xF40000000` | `0xFFFFFDF0CFFFC000` |
| `0x3FFFC000`（最大合法 slide） | `0xFFFFFDF03FFFC000` | `0xFFFFFDF0FDFFC000` | `0xFFFFFE0000000000` | `0xFFFFFDF0FE000000` | `0x4000` | **不成立** | `0xF02000000`（全程最小） | `0xFFFFFDF10DFFC000` |

注：上表 `main` 带 pad `physmap_end` 列由模型按 `core/0007` 公式 `physmap_base + real_phys_size + 0x10000000` 计算；所有行 `physmap_l1_entries` 均为 1，`covered_l1_slots` 均为 `(2015,)`，`ptov_l1_slots_covered` 均为 True，`overlaps_kernel_l1` 均为 False。

### 4.3 `b2(2)` 后到 `b2(7)`：映射窗口、页来源与断言盘点

`b2(2)` 位置在 pinned `:1948`（`if (dynamic_memory_begin > VM_MAX_KERNEL_ADDRESS) panic(...)` 结束之后）。guard `b2(2)` 灭而 `b2(1)` 亮的可疑区间（`:1906-1948`）只有：纯赋值、`static_memory_end = phystokv(topOfKernelData)`（若 `topOfKernelData` 不在 `[gPhysBase, gPhysBase + real_phys_size)` 内会命中 `:387` 裸 `panic`——例如真机 `memSize` 小于 `topOfKernelData - physBase` 偏移，本机暂定值下 `top - gPhysBase = 0x1D5C000 << 0xBE000000`，安全）以及 `:1947` 的 `dynamic_memory_begin > VM_MAX_KERNEL_ADDRESS` panic（本机差值只有约 122 GiB < `VM_MAX - VM_MIN = 576 GiB`，不触发）。

从 `b2(2)` 往后逐项：

#### (a) `alloc_ptpage` 与 `init_ptpages`（`:1950-2018`，守卫点 `b2(3)`）

- **页来源**：RAPHAEL 无 KTRR/CTRR，`alloc_ptpage` 在 `:460-462` 强制 `map_static = FALSE`，**所有** `alloc_ptpage(TRUE)` 与 `alloc_ptpage(FALSE)` 都走 `:476-478`：
  `vaddr = phystokv(avail_start); avail_start += ARM_PGBYTES;`
  其中 `avail_start` 初值 = `args->topOfKernelData`（`:1976`）。
- **TTBR0 / TTBR1 状态澄清**：
  - 直到 `:2184` 之前，**TTBR0_EL1** 一直是由 `start.s` 建立的低 VA V=P bootstrap 表，因此低 VA `0x9c000000` 在 `b2(0)..b2(7)` 全程有效（guard `b2` 全部 `use_io_map=0`，直接写 `0x9c000000` 并做 `dc civac`，guard `core/0007:47-49,75-78`）。`set_mmu_ttb_alternate` 写的其实是 **TTBR1_EL1**（`machine_routines_asm.s:271-281` `msr TTBR1_EL1`），而 `set_mmu_ttb` 写的是 **TTBR0_EL1**（`machine_routines_asm.s:291-299` `msr TTBR0_EL1`）——两个函数名容易让人误记，色带分析必须以汇编实际写的系统寄存器为准。
- **`ptov_table` 建立前（`:2179` 之前）的 `phystokv` 与 `alloc_ptpage` VA 有效性**：`ptov_table` 是 BSS/静态零数组，`phystokv`（`:382-391`）循环因 `ptov_table[i].len == 0` 不命中，fallback 返回 `pa - gPhysBase + gVirtBase`（前提是 `pa` 在 `[gPhysBase, gPhysBase + real_phys_size)` 内，否则裸 `panic`）。`avail_start` 从 `topOfKernelData` 起递增，刚分配的页表页物理地址距 `topOfKernelData` 仅数百 KB，对应 `gVirtBase + offset` VA 落在 `start.s` 已建的 KVA bootstrap 映射内（覆盖 `[gVirtBase, gVirtBase + bootstrap_size)`，`start.s:560-619`），故 `bzero`（`:1831`）、`*l1_tte = ...` 写入和 `kvtophys`（`pmap.c:6881-6896` 先用 `mmu_kvtop` 硬件 `at s1e1r` 翻译，未命中才走 `pmap_vtophys`）均有效。
- **`init_ptpages` 循环本身（`:1818-1842`）**：
  - `l1_tte = tt + L1_index(start)` 只初始化一次，随后 `start += ARM_TT_L1_SIZE`、`l1_tte++`；
  - 若 `*l1_tte == ARM_TTE_EMPTY`（0），调用 `alloc_ptpage` 分配一个物理页、写入 `kvtophys(ptpage) | TABLE | VALID | attrs`、`bzero`（`:1827-1832`）；若 `*l1_tte` 非空则保留原表直接步进（幂等）；
  - **页表映射的是 L1 槽粒度，不是 `start` 起点粒度**：`:2009` `init_ptpages(cpu_tte, gVirtBase, dynamic_memory_begin, ...)` 覆盖 L1 槽 `0x7E0`（2016），为其分配一张完整 L2 表（2048 项覆盖整 64 GiB），所以后续 `LOW_GLOBAL_BASE_ADDRESS`（同槽 `0x7E0`）或低于 `gVirtBase` 的 `segLOWESTKC`（若也在槽 `0x7E0` 内）查到的 L2 表都已存在；
  - `:2017` `init_ptpages(cpu_tte, physmap_base, ROUND_L1(physmap_end), ...)` 对本机参数恰好迭代 1 次，分配 1 张 L2 表给槽 `0x7DF`（2015）。如果 `physmap_base` 或 `ROUND_L1(physmap_end)` 未落在预期槽（模型已证不越界），也没有其他副作用。
- **`:1950-2018` 区间裸 panic 可能性**：本段只有 `assert(!(avail_end & PAGE_MASK))`（`:1994`，`mem_size` 已 round-down，恒过且 RELEASE 本就不编译）和 `phystokv` 对非法 PA 的 panic（仅当 `avail_start` 越过 `gPhysBase + real_phys_size` 时发生；本机 `top` 距窗口末尾还有约 2.94 GiB，页表页只用几 MB，不可能耗尽）。故 `b2(2)` 亮后，`b2(3)` 预期点亮。

#### (b) 段头解析与 `vm_set_page_size`（`:2026-2112`，守卫点 `b2(4)`）

- `getsegdatafromheader`/`getsectdatafromheader` 遍历 `_mh_execute_header` Mach-O load commands；若内核 Mach-O 被正确加载（前序 `arm_slide_rebase_and_sign_image`、`ml_parse_cpu_topology` 已过， Mach-O 头部已读），纯内存读取安全。`kernel_mach_header_is_in_fileset` 块（`:2060-2097`）内的断言全是 `assert`（RELEASE 不编译），裸 `panic` 无新增；`PE_parse_boot_argn("use_contiguous_hint", ...)`（`:2099`）只是解析字符串。
- `end_kern = round_page(segHIGHESTKC ? segHIGHESTKC : getlastkerneladdr())`（`:2110`）：`getlastkerneladdr` 调 `getlastaddr(&_mh_execute_header)`（`libkern/kernel_mach_header.c:80-83`）取最高段地址，纯计算。
- `vm_set_page_size`（`osfmk/vm/vm_resident.c:522-535`）：只设 `page_size = PAGE_SIZE = 0x4000`、`page_mask`、`page_shift`，唯一 `panic` 是 `page_mask & page_size != 0`（2 的幂不成立才触发，`0x4000` 恒过）。无 MMIO、无锁、无分配。**预期 `b2(4)` 点亮**。

#### (c) `arm_vm_prot_init(args)`（`:2133`，函数体 `:1265-1480`，守卫点 `b2(5)`）

**在 RAPHAEL 不是空操作**：它设置 `segLOWESTTEXT`/`segLOWEST`/`segLOWESTRO`（`:1267-1298`），读取 DT `chosen/memory-map` 的 `TrustCache`/`AuxKC`（`:1300-1395`），并用 `arm_vm_page_granular_*` 把各内核段权限写入 **`cpu_tte` 对应的页表**（`arm_kva_to_tte` 从 `cpu_tte` 全局变量开始走 L1/L2，`:895-901`），为随后 TTBR1 切到 `cpu_tte` 准备内核段映射。`!XNU_MONITOR` 路径不写 Apple KTRR/CTRR/AMCC 保护寄存器（`arm_vm_prot_finalize` 的 KTRR 锁页在 `:1727+` 且 KTRR 宏未定义）。

RELEASE 下仍会触发的**非 `assert` panic/异常点**（若真机 DT/boot 几何异常，`b2(4)` 亮而 `b2(5)` 灭时优先怀疑）：
1. `SecureDTLookupEntry(NULL, "chosen/memory-map", &memory_map)` 失败时 `:1315` `assert(err == kSuccess)` 在 RELEASE 为空，随后 `:1317` 把可能无效的 `memory_map` 传给 `SecureDTGetProperty`（DT 缺 `chosen/memory-map` 属于异常 DT，open-item）；TrustCache 属性存在但大小不对在 `:1320` **裸 panic**；
2. TrustCache `paddr` 超出 `[gPhysBase, gPhysBase + real_phys_size)` 时 `phystokv` 在 `:388` **裸 panic**；
3. RELEASE 专属分支 `#if !(DEVELOPMENT || DEBUG)`：若 `trustCacheRegion >= segLOWEST`（TrustCache 不在内核 `segLOWEST` 以下），`:1339` **裸 panic**（`TrustCache region is in an unexpected place`）；若 `segSizeEXTRADATA != 0` 且 `segEXTRADATA > segLOWEST`，`:1354` **裸 panic**；AuxKC 属性 size 断言在 RELEASE 虽为空，但 `auxkc_base`/`auxkc_header_range` 地址为 0 之外的布局冲突会命中 `:1387` `auxkc_base ... not below segLOWEST` **裸 panic**（注意 `auxkc_base < segLOWEST` 条件判断后走 `:1394` 映射，若 DT `AuxKC` 的 `paddr` 非法先由 `phystokv` 在 `:388` panic）；
4. 段映射时的页表写入：`arm_vm_page_granular_helper`（`:1018-1032`）遇到非 TABLE 的 L2 TTE 会调用 `alloc_ptpage` 新建 L3 页表并写 `*tte2`。若某内核段 VA 不在 L1 槽 `0x7E0`（例如 `segLOWESTKC` 或 `segEXTRADATA` 低于 `0xFFFFFE0000000000` 即低于 `VM_MIN`），`cpu_tte` 对应 L1 TTE 为空 -> `arm_kva_to_tte` 的 `L2_TABLE_VA` 对 `phystokv(0)` 调用，**在 `:388` panic**。正常内核链接 `segLOWEST` 以上都在槽 `0x7E0`，风险取决于真机 Mach-O 段布局。

在这些 DT/Mach-O 参数正常时（与 retry-10 同布局），`b2(5)` 预期点亮。

#### (d) low-globals L3 页表与 `init_ptpages` 动态段（`:2140-2164`，守卫点 `b2(6)`）

- `:2140-2145`：`va_l1 = va_l2 = LOW_GLOBAL_BASE_ADDRESS`（`0xFFFFFE0000000000`），`cpu_l1_tte = cpu_tte + L1_index(va_l1)`；由于槽 `0x7E0` 的 L2 表已在 `:2009` 建立，`cpu_l2_tte = phystokv(*cpu_l1_tte & MASK) + L2_INDEX(va_l2)` 指向有效 L2 页，随后 `alloc_ptpage(TRUE)`（实际 `map_static=FALSE`，从 `avail_start` 取物理页，此时 `ptov_table` 仍空，返回 `gVirtBase` 窗口 VA）分配给 `LOW_GLOBAL_BASE_ADDRESS` 的 32 MiB twig 对应的 L3 表并写 `*cpu_l2_tte`。后续 `pmap_bootstrap`/`machine_init` 再填充低全局页内容，此处只建空 L3 表。
- `:2157`（`ARM_LARGE_MEMORY` 分支）：`init_ptpages(cpu_tte, dynamic_memory_begin, ROUND_L1(dynamic_memory_begin), FALSE, ...)`：
  本机 `dynamic_memory_begin = 0xFFFFFE0007D5C000` 在 L1 槽 `0x7E0` 内，`ROUND_L1(dynamic_memory_begin) = 0xFFFFFE1000000000`（`VM_MIN + 64 GiB`）；`start < end` 迭代一次即跳到 `end`，而槽 `0x7E0` 的 L1 TTE 非空（`:1827` 跳过分配），因此这次 `init_ptpages` **实际不分配新页、不写任何新 L1 TTE**，随后函数很快返回。这里不会 panic，**预期 `b2(6)` 点亮**。

#### (e) `arm_vm_physmap_init`（`:2179`，函数体 `:1621-1644`；守卫点 `b2(7)` 在 `:2179` 之后、`:2180` 之前）

- `arm_set_user_tbi`（`:2177`）：因 `!__ARM_KERNEL_PROTECT__` 执行，`get_tcr()` 后 OR 入 `TCR_TBI0_TOPBYTE_IGNORED` 再 `set_tcr()` 并保存到 `sysreg_restore.tcr_el1`（`:1785-1794`），纯系统寄存器操作，不写外设 MMIO（Cortex-A76/A55 支持 TBI）。
- `arm_vm_physmap_init` 建 **2 个** PTOV 条目（`:1628-1635`），两条 `arm_vm_physmap_slide` 都带 `ARM64_GRANULE_ALLOW_BLOCK | ARM64_GRANULE_ALLOW_HINT`（故会执行 twig block 对齐 `:1528-1536`）：
  - **全局 `ptov_table` 尚未更新**：`arm_vm_physmap_init` 在 `:1643` 最后一步才 `memcpy(ptov_table, temp_ptov_table, ...)`，因此在函数内部 `phystokv`/`L2_TABLE_VA`/`alloc_ptpage` 仍走旧的 `gVirtBase` fallback —— 这些地址在当前激活的 bootstrap TTBR1 中依然映射有效，`bzero` 不会出错；
  - `arm_vm_physmap_slide` 内部 `arm_vm_page_granular_prot` 写的是 `cpu_tte` 页表（`arm_kva_to_tte` 用的是 `cpu_tte` 全局指针，不是 bootstrap L1 表），为切到 `cpu_tte` 后的 physmap 窗口准备映射；
  - `:1631` `arm_vm_page_granular_RWNX(end_kern, phystokv(topOfKernelData) - end_kern, ...)` 映射 `[end_kern, phystokv(top))` 的启动数据窗口。若真机 `topOfKernelData` 异常小导致 `phystokv(top) < end_kern`，无符号 `size` 会下溢成巨大值，循环 `_end - align_start >= ARM_TT_L2_SIZE`（`:1127`）将长时间步进并在遇到未分配 L1/L2 表时 panic 或死循环——本机 `top = 0x81D5C000`（`phystokv` 后 `0xFFFFFE0007D5C000`）大于 `end_kern`（内核镜像末端 KVA 约 `0xFFFFFE0007...` 量级，layout.py `:693` 已强制 `xnu_top_of_kernel_data >= image_end`），正常不触发；
  - `:1517` 表上限 panic：只写 2 条，`ptov_index` 最大到 2，**永不触发**；
  - `:1637` `assert(last <= physmap_end)`：**guard 无 pad 在 65504/65536 slide 上条件为假，但 guard RELEASE 的 `assert` 为空操作，不 panic、不中断，继续执行 `:1641-1643` 排序与拷贝并返回，点亮 `b2(7)`**。
- **TTBR 切换三步（`:2180-2192`）在 `b2(7)` 之后**：
  1. `:2180` `set_mmu_ttb_alternate(cpu_ttep & TTBR_BADDR_MASK)`：`msr TTBR1_EL1` 切内核页表到 `cpu_tte`。`cpu_tte` 已包含：内核代码/数据段映射（`arm_vm_prot_init`）、`[gVirtBase, dynamic_memory_begin)` 的 L2 表覆盖、`end_kern..topOfKernelData` 窗口（`:1631`）、low-globals 的 L3 空表（`:2144`）、physmap 条目 0/1 的实际映射（`arm_vm_physmap_slide` 内 `arm_vm_page_granular_prot` 建立）。当前 PC、栈与静态全局变量均在内核段映射内；
  2. `:2182` `ml_enable_monitor()`：本仓由 `core/0001` 新增的 `osfmk/arm64/generic_arm64_support.c` 空函数提供定义（`core/0001:596-600`，`files.arm64` 按 `optional nos_arm_asm` 编译，`core/0001:752`），直接 `ret`；
  3. `:2184` `set_mmu_ttb(invalid_ttep & TTBR_BADDR_MASK)`：`msr TTBR0_EL1` 切到 `invalid_tte`（在 `:1983-1985` 分配并 `bzero` 的全零页）。此后任何低 VA（包括 `0x9c000000`）访问立即 translation fault；紧接着 `:2186` `flush_mmu_tlb()`、`:2187` `kva_active = TRUE`、`:2189` `cpu_tte = phystokv(cpu_ttep)` 与 `:2190` `invalid_tte = phystokv(invalid_ttep)` —— 此时 `ptov_table` 已填充，`phystokv` 把页表 PA 映射到 physmap 窗口内的新 VA，且该窗口已在 `cpu_tte` 中建好映射，指针切换无缝完成。`cpu_tte` 旧 `gVirtBase` 指针值在 `:2180..:2189` 之间从未被解引用。

### 4.4 TTBR0 切换后到 `pmap_bootstrap`（`:2192-2283`）——为什么没有 `ml_io_map` 检查点

- guard 有意把 `:2184` 之后、`pmap_bootstrap` 之前留作**无检查点过渡区**（guard `core/0007` 注释第 21-24 行：b2 格在 TTBR0 切换前用低 VA，b1 格覆盖 `pmap_bootstrap` 与 L3 循环之后）。这段无检查点代码依次执行：
  - 内核 collection/段边界计算与 `arm_vm_kernelcache_phys_*` 记账（`:2217-2253`）；非 fileset Mach-O 下 `:2249-2250` 是 `assert`（RELEASE 不编译）；
  - `arm_vm_auxkc_init()`（`:2223`）：仅当 `auxkc_mh != 0 && auxkc_base != 0`（即 `arm_vm_prot_init` 读到 DT `AuxKC`）才进入；进入后若 `segLOWESTAuxKC != segLOWEST` 有**裸 panic**（`:1213-1216`）。若无 `AuxKC` 直接返回 `false`；
  - `dynamic_memory_begin = ROUND_TWIG(dynamic_memory_begin)`（`:2255` -> `0xFFFFFE0008000000`）。
- **为什么此处 `ml_io_map` 不可用**（三重原因，按代码顺序）：
  1. **`startup_phase` 仍处于早期**：`kernel_startup_bootstrap()`（`arm_init.c:485`，在 `arm_vm_init` 之前）执行到 `STARTUP_SUB_LOCKS`（`osfmk/kern/startup.c:262-285`），`startup_phase` 为 `STARTUP_SUB_LOCKS`（枚举值 3，`osfmk/kern/startup.h:58-63`），`STARTUP_SUB_KMEM` 为 6，故 `io_map` 走 `startup_phase < STARTUP_SUB_KMEM` 分支（`osfmk/arm/io_map.c:101`）——这个分支本身在 `arm_vm_init` 后段也可用（`startup_phase` 直到 `arm_init.c:580` 才推进到 `STARTUP_SUB_KPRINTF`），它不要求 `kmem` 已初始化；
  2. **`virtual_space_start` 尚未赋值**：它是 `osfmk/vm/vm_resident.c:201` 的 BSS 全局 `vm_offset_t`，初值 **0**，直到 `pmap_bootstrap` 末尾 `:2356` `virtual_space_start = vstart` 才被赋值。在此之前调 `io_map` 会从 `start = 0`（低 VA 0）开始分配（`io_map.c:105-106`），而低 VA 0 既在 TTBR0 `invalid_ttep` 下无映射，又会被 `pmap_ttne` 的 `addr < pmap->min` 边界检查拒绝；
  3. **`kernel_pmap` 页表根指针与 L3 表未就绪**：`kernel_pmap` 常量指针本身非空（`pmap.c:421` `= &kernel_pmap_store`），但 `kernel_pmap->tte`/`ttep`/`min`/`max` 是在 `pmap_bootstrap`（`pmap.c:2256-2259`）里才赋值的。即便手动绕过 1、2，`pmap_map_bd`（`pmap.c:1959-1963`）对 `pmap_pte(kernel_pmap, vaddr)` 返回 `PT_ENTRY_NULL` 时**无条件裸 `panic("pmap_map_bd")`**。而 `pmap_ttne`（`osfmk/arm/pmap/pmap_pt_geometry.h:533-584`）逐级检查 L1/L2 TTE 必须是 `TABLE|VALID`，否则返回 NULL：
     - 只建 L2 表（`init_ptpages`）而没有 L3 页表时，L2 TTE 是空的，`pmap_ttne` 走到 L3 前一步就会因 L2 TTE 非 TABLE 返回 NULL；
     - 只有 `:2302-2333` 的 L3 循环给动态区对应的 L2 槽装上 L3 表后，`ml_io_map` 分配的首段地址才能在 `pmap_tt3e`（`pmap_pt_geometry.h:612-615,640-643`）找到非空 L3 PTE 页。
  因此：**`ml_io_map` 的最早安全点 = `pmap_bootstrap` 完成（`pmap.c:2356` 设置 `virtual_space_start`）且 `:2302-2333` L3 循环覆盖目标 VA 之后**；guard 的第一个 post-`ml_io_map` 检查点 `b1(2)` 恰好放在 `:2333` 之后，位置精确满足该前置条件。

### 4.5 `pmap_bootstrap(dynamic_memory_begin)`（`:2283`，函数体 `pmap.c:2220-2411`）内部断言与分配

`pmap_bootstrap` 在 `!XNU_MONITOR`、`KASAN=0`、`HAS_APPLE_PAC` 未定义（`RAPHAEL.h` 不设 PAC）下：
- `lck_grp_init` 初始化锁组，设置 `kernel_pmap` 字段（`pmap.c:2225,2256-2287`）；
- `pmap_data_bootstrap()`（`pmap.c:2318` -> `osfmk/arm/pmap/pmap_data.c:571` 起）：
  - 纯算术计算 `ptd_per_page`（断言 `:599,610` 在 RELEASE 为空）；
  - 用 `mem_size` 计算 PTD 页数、`npages = atop(mem_size)`，所有结构体（`pp_attr_table`、`io_attr_table`、`pv_head_table`、`ptd_root_table`）都从 `avail_start`（物理地址 bump 分配）分配并用 `phystokv(avail_start)` 得到 VA（`pmap_data.c:665-697`）——此时 `ptov_table` 有效，`phystokv` 返回 physmap 条目 1 内的 VA，该 VA 已被 `arm_vm_physmap_slide` 在 `cpu_tte` 中建立映射；
  - `memset` 清零、`ptd_bootstrap`、`pmap_load_io_rgns`（扫描 DT `pmap-io-ranges`；若 DT 该属性格式异常可能有 panic，属 DT 依赖，标 open-item）；
  - 内存量估算：`mem_size ≈ 2.97 GiB` 对应 `npages ≈ 194,560` 个 16 KiB 页，`pp_attr_table` + `pv_head_table` + PTD 根表合计约数 MB（`avail_start` 距 `avail_end` 还有约 2.9 GiB），不会耗尽物理页；
- `uat_bootstrap()`（`pmap.c:2323`）与 `sart_bootstrap()`（`pmap.c:2329`）：RAPHAEL 编译的是 `core/0001` 新增的 `osfmk/arm64/ppl/uat.h` 与 `sart.h` 中的 `static inline void` **空内联桩**（`core/0001:646-651,621-626`，条件 `#if defined(RAPHAEL)`），无 MMIO、无副作用；
- 随后 `pmap.c:2335-2357` 分配 ASID bitmap 并清零、`vm_first_phys = gPhysBase`、`vm_last_phys = trunc_page(avail_end)`、设置 `virtual_space_start = vstart`、`virtual_space_end = VM_MAX_KERNEL_ADDRESS`，最后 `:2410` `avail_start = round_page(avail_start)`。无必然 panic 点（仅 `:2298,2299` `_Static_assert` 编译期常量检查）。完成后 `pmap_bootstrap` 返回。

### 4.6 动态区 L3 循环、`pmap_init_pte_page` 与 heap/CPU windows L1-L3 初始化（`:2285-2408`）

- **`disable_preemption()`（`:2285`）**：宏到 `_disable_preemption()`（`osfmk/kern/cpu_data.h:53-55`），递增当前线程 `machine.preemption_count`。`arm_init` 已在 `arm_init.c:467-479` 建好 `thread_bootstrap()` 并 `machine_set_current_thread(thread)`，把 `preemption_count` 设为 0；因此这里递增到 1，`current_thread()` 有效。
- **动态区 L3 页表循环（`:2293-2333`）与 `ml_io_map` 可用窗口定量**（本机 `mem_size = 0xbe000000`，`Video.v_height * Video.v_rowBytes = 0`）：
  - `mem_segments = (mem_size + 0x0FFFFFFF) >> 28`（每 256 MiB 一个 segment）= `(0xbe000000 + 0xfffffff) >> 28 = 12`；
  - `va_l1 = dynamic_memory_begin = 0xFFFFFE0008000000`，未对齐余量计算 `va_l1_end - va_l1` 原始值 = `((2 + 12*10) << 20) = 122 MiB`；`:2298` 按 32 MiB 向上对齐后为 **`128 MiB`（`0x8000000`）**，即 `va_l1_end = 0xFFFFFE0080000000`；
  - 内层循环为每个 32 MiB L2 槽分配一页 L3 页表（共 **4 张** L3 页），调用 `pmap_init_pte_page(kernel_pmap, ptp, va_l2, 3, TRUE)`（`pmap.c:6974-6999`）：
    - `:6982` 用 `ml_static_vtop(pte_p)` 反查物理地址（`arm_vm_init.c:420-432`）：`pte_p` 在 physmap 条目 1 内，`ml_static_vtop` 直接命中 `ptov_table` 返回对应 PA，不触发 `:427-430` 的 illegal VA panic；
    - `pvh_test_type` 为 `PVH_TYPE_NULL` 时 `ptd_alloc` 从 `pmap_data_bootstrap` 预分配的 PTD 池取描述符（池容量按 2 倍物理内存 leaf 页表数预留，远大于这里 4 张表），若返回 NULL 有裸 panic `:6993`（容量充足不会发生）；若 `pvh` 类型已非 NULL 且 `alloc_ptd` 分支未走，`:6999` 有裸 panic（此处 L3 页都是刚分配的新物理页，不会已有 PVH 项）；
  - `ml_io_map` 窗口容量核对：`io_map` 早期路径每次把 `virtual_space_start` 增加 `round_page(size)`（`io_map.c:105-106`）。guard 的 `ml_io_map` 单次 `size = 0x9A4000`（10,108,928 B = 9.640625 MiB，已是 `0x4000` 整数倍），4 次（`b1(2..5)` 各一次，加上后续 `bar_io(5)` 等）——其中 **`arm_vm_init` 内 4 次共消耗 `0x2690000` = 40,435,712 B = 38.5625 MiB**，远在 128 MiB L3 覆盖窗口之内（剩余 `89.4375 MiB`）；4 次分配起点偏移分别为 `0`、`0x9A4000`、`0x1348000`、`0x1CEC000`，第 4 次末端虽跨过第一个 32 MiB 槽边界进入第二个 L2 槽，但第二个 L2 槽同样在已建 L3 表范围内（全部 4 张 L3 表共 128 MiB）。模型对 `video_area = 0 / 1080*4320 / 2340*4320` 及不同 `dynamic_memory_begin` 偏移做了双实现逐页验证，全部 `all_pages_have_l3_table == True` 且 `all_above_pmap_min == True`。
  - `pmap_map_bd` 写 PTE 时属性为 `CACHE_ATTRINDX_DISABLE`（非缓存，默认分支 `pmap.c:1942-1944`），写后 `flush_mmu_tlb_region`（`:1990-1993`）；guard 的 `use_io_map` 分支不再做 `dc civac` 是正确的（guard `core/0007:56-67`）。`ml_io_map` 返回 `va` 非 0（`virtual_space_start` 为高位内核 VA），guard 辅助函数 `if (va == 0) return;` 保护分支不会触发。
  - 因此 `b1(2)` 的前置条件链完整成立；若 `pmap_bootstrap` 内部 DT 属性异常或 `pmap_init_pte_page` PTD 分配异常，`b1(2)` 会灭。
- **heap L1->L2 `init_ptpages`（`:2348-2351`，守卫点 `b1(3)`）**：
  - 在 `ARM_LARGE_MEMORY` 下 KTRR 与非 KTRR 两分支相同：`init_ptpages(cpu_tte, KERNEL_PMAP_HEAP_RANGE_START & ~ARM_TT_L1_OFFMASK, VM_MAX_KERNEL_ADDRESS, FALSE, ...)`；
  - 起点 `0xFFFFFE1000000000`（L1 index 2017），`end = 0xFFFFFE8FFFFFFFFF`：迭代覆盖 L1 index **2017..2024 共 8 个 L1 槽**，分配 8 张 L2 表。页来源 `alloc_ptpage(FALSE)` = `phystokv(avail_start)`（physmap 条目 1 内 VA，已在 `cpu_tte` 中映射），`bzero` 有效；8 张 L2 表分配的物理页远小于剩余 2.9 GiB。无断言/panic，**`b1(3)` 预期点亮**。
- **CPU windows L3 循环（`:2359-2395`，守卫点 `b1(4)`）**：
  - `va_l1 = (VM_MAX_KERNEL_ADDRESS & CPUWINDOWS_BASE_MASK) - PE_EARLY_BOOT_VA`：`VM_MAX & 0xFFFFFFFFFFD00000 = 0xFFFFFE8FFFD00000`（仍在 L1 槽 2024 内），减去 `PE_EARLY_BOOT_VA`（KiB 级页对齐值）后仍深在 L1 槽 **2024** 内，`va_l1_end = VM_MAX_KERNEL_ADDRESS = 0xFFFFFE8FFFFFFFFF`；
  - L1 槽 2024 的 L2 表已由 `b1(3)` 前一步的 `init_ptpages` 建好，`*cpu_l1_tte` 非空；内层循环分配 1～2 张 L3 表并调用 `pmap_init_pte_page`（前置条件同前，安全）。**`b1(4)` 预期点亮**。
- **`patch_low_glo_static_region` 与 `enable_preemption`（`:2402-2409`，守卫点 `b1(5)` 在 `:2408` 之后、`:2409` 之前）**：
  - `:2402` 页对齐 `avail_start`、`:2407` 写全局 `first_avail`（内核数据段内，已映射）；
  - `patch_low_glo_static_region(args->topOfKernelData, avail_start - args->topOfKernelData)`（`osfmk/arm64/lowmem_vectors.c:98-139`）：`lowGlo` 是普通 C 全局变量（`lowmem_vectors.c:51` 定义于 `__DATA` 段），**不是**裸 `LOW_GLOBAL_BASE_ADDRESS` 地址，因此写入的是已被 `arm_vm_prot_init`/`segDATAB` 映射的内核数据页，安全。函数内 `assertf((vm_first_phys != 0) && (vm_last_phys != 0), ...)`（`:109`）与 `assertf(physmap_base != 0 && physmap_end != 0)`（`:135`）在 RELEASE 均为空操作（即便开启，`gPhysBase = 0x80000000`、`physmap_base/end` 也非 0）；`:137-138` 把**未含 pad 的 `physmap_end`**写入 `lowGlo.lgPhysMapEnd`（这正是 guard 与 `main` 在外部可见契约上的直接差异点）。完成后点亮 **`b1(5)`**。
  - `enable_preemption()`（`:2409`）在 `b1(5)` 之后执行：`preemption_disable.c:190-206` 读 `current_thread()->machine.preemption_count`，若 `count == 0` 调 `_enable_preemption_underflow()` **裸 `panic("Preemption count underflow")`**（`:172`），否则减 1 写回并做 `kernel_preempt_check`（`SCHED_HYGIENE_DEBUG` 在 RELEASE 未定义；`kernel_preempt_check` 检查 `cpu_pending_ast & AST_URGENT` 时若置位会调 `ast_taken_kernel()` —— `cpu_pending_ast` 本阶段应为 0，属调度早期假设）。

---

## 5. 下一轮真机色带判读手册（guard `core/0007` 布局）

### 5.1 格子几何与颜色/画法参数

来源：guard `core/0007:29-85`（`raphael_arm_init_bar_impl`）、`:132-158`（`arm_init` 调用点）。

- 白色竖条 `0xFFFFFFFF`（BGRX 白），宽 `110` 像素，列起点 `x0 = idx * 135`，相邻列间隔 `25` 像素不重叠：
  - `band0`：`y = 250..799`，低 VA 直写（`idx0..4`）或 `ml_io_map`（`idx5..7`）。本卡相关的是 `band0 idx4`（`x=540..650`，`arm_vm_init` 前最后一个低 VA 格）和 **`band0 idx5`**（`x=675..785`，`bar_io(5)`，`arm_vm_init` 返回后第一格）。
  - `band1`：`y = 850..1399`。`idx0`（`x=0..110`）、`idx1`（`x=135..245`）是 `arm_init` 进入 `arm_vm_init` 之前的低 VA 阶段格（分别在 `configure_misc_apple_regs(true)` 后和 `ml_parse_cpu_topology` 后）。**`idx2..5` 全部专属于 `arm_vm_init` 内的 `ml_io_map` 检查点 `b1(2..5)`**（`x` 范围分别为 270..379、405..514、540..649、675..784），`idx6..7` 未被使用。
  - `band2`：`y = 1450..1999`。`idx0..7` 全部是 `arm_vm_init` 内低 VA `0x9c000000` 直写 + `dc civac` 检查点（`b2(0..7)`），x 范围分别为 `135*idx` 到 `135*idx + 110`（如 `idx7` 为 `945..1054`）。
- 由于 `band0`/`band1`/`band2` 纵向区间互不重叠、列起点只在各自 band 内对齐，且**没有任何格子做清屏或全帧填色**，后一格点亮不会擦掉前一格；`ml_io_map` 写的是非缓存映射且**不会清除低 VA 已写像素对应的 DRAM 内容**（写的是同一物理 framebuffer `0x9c000000` 的不同行/列矩形），所以所有已亮格会保持常亮直到内核 panic 后外设/DDR 停止刷新或后续 bring-up 整屏填色（`raphael_bringup` 在 `bar_io(7)` 之后才执行）。
- 注意：蓝屏底色（`arm_init` 蓝标 `XNU_BOOT_ARGS` 清全屏为蓝）仍在非白格区域可见；`panic` 在本机无串口/panic 文本显示、可能 halt 或等看门狗（参考 `docs/early-console-options-analysis.md:126-168`），所以“格子停住不动/不再增加”就是定位信号。

### 5.2 `b2` 与 `b1` 各格亮/灭组合对照表

下面按“当前已稳定亮起的最后一格”给出代码区间含义与首要怀疑方向（表中 pinned 行号均指未插桩的 `arm_vm_init.c`；guard patched `arm_vm_init.c` 行号一并列出供补丁核对）。

| 观测色带状态（亮） | 下一未亮格对应的代码区间（pinned 行号；guard patched 行号） | 该格绘制方式 | 区间含义与首要怀疑点 |
| --- | --- | --- | --- |
| 蓝标在，`band2 idx0` 灭（`bar_low(4)` 亮、`band1 idx0/1` 亮） | `arm_vm_init` 入口到 `:1863`（guard `arm_init.c:675` 调 `arm_vm_init`；`b2(0)` 在 guard `arm_vm_init.c:1863`、pinned `:1859` 后） | `b2(0)` 低 VA | 尚未进 `arm_vm_init` 主体或入口早期异常；若已实测 `band2 idx0` 亮则本行跳过 |
| `b2(0)` 亮，`b2(1)` 灭 | `:1863-1903`：`gVirtBase/gPhysBase/real_phys_size/mem_size` 计算、`physmap_l1_entries`/`physmap_base`、**`early_random()`**（`b2(1)` 在 guard `:1908`，紧跟 pinned `:1903` `early_random()` 赋值行之后） | `b2(1)` 低 VA | **当前真机已观测状态**。锁定 `early_random()` 内部阻塞/panic（`T-M1-42` `random-seed`），或 `!ARM_LARGE_MEMORY` 下 `:1891` panic（RAPHAEL `ARM_LARGE_MEMORY=1` 不编译） |
| `b2(1)` 亮，`b2(2)` 灭 | `:1904-1948`（`b2(2)` 在 guard `:1954`，pinned `:1948` 后）：加 slide、`static_memory_end = phystokv(top)`、`physmap_end`/`dynamic_memory_begin`、`:1946` `dynamic_memory_begin > VM_MAX` 检查 | `b2(2)` 低 VA | 本机参数纯算术恒过；仅当真机 `memSize` 太小使 `phystokv(top)` 越界（`:387-390` `phystokv: illegal PA` 裸 panic）或 `dynamic_memory_begin > VM_MAX`（`:1947` panic）时命中 |
| `b2(2)` 亮，`b2(3)` 灭 | `:1949-2018`（`b2(3)` 在 guard `:2025`，pinned `:2018` `#endif` 后）：分配 `invalid_tte`/`cpu_tte`、`:2009` 内核静态区 `init_ptpages`、`:2017` physmap `init_ptpages`（含 `ROUND_L1(physmap_end)`） | `b2(3)` 低 VA | 页表页 `alloc_ptpage`/`phystokv` 异常或页表写入异常；按 §4.2 模型 guard 无 pad 在本机不会跨 `VM_MIN` 或缺 L1 表，故此处若灭应优先怀疑**真机 `memSize`/`topOfKernelData` 偏离暂定值**而非 pad 缺失 |
| `b2(3)` 亮，`b2(4)` 灭 | `:2019-2112`（`b2(4)` 在 guard `:2120`，紧跟 `:2112` `vm_set_page_size()`）：Mach-O 段解析、fileset 段断言、`:2110` `end_kern`、`:2112` `vm_set_page_size` | `b2(4)` 低 VA | Mach-O 段指针读取异常，或 `__ARM_KERNEL_PROTECT__` 若意外开启时 `:2023` EL0 映射展开；`vm_set_page_size` 本身无风险 |
| `b2(4)` 亮，`b2(5)` 灭 | `:2113-2133`：`arm_vm_prot_init(args)`（`:1265-1480`）（`b2(5)` 在 guard `:2142`） | `b2(5)` 低 VA | **重点看 DT/Mach-O 段布局**：TrustCache 位置 panic（`:1339` RELEASE 裸 panic）、`phystokv` 非法 PA（`:388`）、`EXTRADATA`（`:1354`）/`AuxKC`（`:1387`）位置 panic、段 VA 跨到无 L2 表的 L1 槽导致 `phystokv(0)`。均非 `assert`，RELEASE 也会触发 |
| `b2(5)` 亮，`b2(6)` 灭 | `:2134-2164`（`b2(6)` 在 guard `:2174`，pinned `:2164` `#endif` 后）：low-globals L3 表分配（`:2140-2145`）与 `:2157` 动态 `init_ptpages` | `b2(6)` 低 VA | 极窄：仅 low-globals L1 TTE 意外为空（正常槽 `0x7E0` 已在 `:2009` 建好，若 `gVirtBase` 与 `VM_MIN` 不在同一 L1 槽才会发生）或 `alloc_ptpage` 越界 |
| `b2(6)` 亮，`b2(7)` 灭 | `:2165-2179`：`mt_early_init`（`CPU_COUNTERS` 关闭时不编译）、`arm_set_user_tbi()`（`:2177`）、**`arm_vm_physmap_init(args)`**（`:1621-1644`）（`b2(7)` 在 guard `:2190`，pinned `:2179` 之后） | `b2(7)` 低 VA | 若 TBI 写 TCR 触发异常（Cortex-A76 支持 TBI，概率极低）或 `arm_vm_physmap_init` 内 `arm_vm_page_granular_prot` 页表遍历/`phystokv(top) - end_kern` 窗口异常；**若是 `mach_assert` 构建，`1637` 无 pad PTOV 断言 panic 就在此区间（65504/65536 概率）；guard 是 RELEASE，此处不命中该断言** |
| `b2(7)` 亮，`b1(2)` 灭（`band1 idx2` 灭；`band1 idx0/1` 仍亮属前段） | **最长无插桩过渡区**（`b1(2)` 在 guard `:2345`，pinned `:2333` `}` 后）：TTBR1 切 `cpu_tte`（`:2180`）、`ml_enable_monitor`（空桩）、**TTBR0 切 `invalid_ttep`（`:2184`）**、`phystokv` 重定位 `cpu_tte`（`:2189`）、AuxKC fixup（`:2223-2237`）、`pmap_bootstrap`（`:2283`，含 `pmap_data_bootstrap`、DT io-ranges、UAT/SART 空桩）、`disable_preemption`（`:2285`）、动态 L3 循环（`:2302-2333`，`pmap_init_pte_page`） | `b1(2)` 首次使用 `ml_io_map` | 本区间失败来源多，建议用一次性最小插桩细分（见 §5.3）：优先怀疑 (1) TTBR1 切换后 `cpu_tte` 缺某段/栈映射导致取指或访存 fault；(2) TTBR0 切 `invalid_ttep` 后某处仍解引用低 VA（`b1(2)` 之前的代码不画低 VA 色条，但内核若访问低 VA 常量表/字符串/指针会 fault）；(3) `pmap_data_bootstrap`/`pmap_load_io_rgns` 的 DT 处理 panic；(4) `arm_vm_auxkc_init` `:1213` panic（仅 DT 有 AuxKC 时） |
| `b1(2)` 亮，`b1(3)` 灭 | `:2334-2352`（`b1(3)` 在 guard `:2365`）：heap 区 `init_ptpages`（`:2350`） | `b1(3)` `ml_io_map` | 仅 8 个 L1 槽的 L2 表分配（`phystokv` + `bzero`）或 `ml_io_map` 在 L3 循环后页表查找异常；若灭优先怀疑 `b1(2)` 画色后 TLB/内存状态而非 `init_ptpages` 本身 |
| `b1(3)` 亮，`b1(4)` 灭 | `:2353-2395`（`b1(4)` 在 guard `:2409`）：CPU windows L3 页表循环 | `b1(4)` `ml_io_map` | 区间窄（1～2 张 L3 表分配与 `pmap_init_pte_page`）；若灭多指向 `pmap_init_pte_page` PTD/PVH 状态异常 |
| `b1(4)` 亮，`b1(5)` 灭 | `:2396-2408`（`b1(5)` 在 guard `:2423`，紧跟 `:2408` `patch_low_glo_static_region`）：`avail_start` 对齐、`first_avail`、写 `lowGlo` 结构字段 | `b1(5)` `ml_io_map` | 区间极短：仅 `lowGlo` 数据页写与 `ml_io_map` 自身；若 `b1(4)` 的 `ml_io_map` 刚成功而 `b1(5)` 的 `ml_io_map` 失败，指向 `virtual_space_start` 推进后 L3 覆盖问题（但模型已证 4 次只用 38.56 MiB < 128 MiB 窗口，理论不会越界）或 `lowGlo` 写 fault |

### 5.3 “`arm_vm_init` 已返回但 `band0 idx5`（`bar_io(5)`）未亮”的两种区分判据

先把几何事实钉死：guard 的 `arm_init` 在 `arm_vm_init(xmaxmem, args)`（guard `arm_init.c:675`）**下一行**就是 `raphael_arm_init_bar_io(5)`（guard `arm_init.c:676`），中间没有任何函数调用。`bar_io(5)` 与 `b1(2..5)` 调用的是**同一个** `raphael_arm_init_bar_impl(band=0, idx=5, use_io_map=1)` 函数、同一个 `ml_io_map(0x9c000000, 0x9a4000)`（guard `core/0007:44`），只是画的 `y` 范围从 `850..1400` 换成 `250..800`、`x` 范围换成 `675..785`（`x` 与 `b1(2..5)` 的 `idx2..4` 列均不重叠；`band0` 原有 `idx0..4` 中 `idx4` 到 `x=649` 为止，也不重叠）。

**判据 1（完全用现有色带，无需改代码）：**
- 若 `band1 idx2..5` **全亮**（尤其 `b1(5)` 已亮）而 `band0 idx5` 灭，同时 `band0 idx0..4` 蓝标前低 VA 格保持原样未被清掉：
  - `ml_io_map` 机制本身**已经在 `arm_vm_init` 内被证明连续成功过 4 次**，最后一次 `b1(5)` 距函数返回只剩 `enable_preemption()` 和函数尾声；
  - 因此嫌疑范围被压缩到两个紧邻点：
    - **点 A（`ml_io_map` / `bar_io(5)` 绘制侧）**：`bar_io(5)` 内部 `ml_io_map`（`pmap_map_bd` 写 PTE 或 `flush_mmu_tlb_region`）或写屏矩形本身失败/异常（`ml_io_map` 返回 0 时 helper 静默 `return` —— 但由于 `virtual_space_start` 在 `b1` 后已是高 VA，几乎不可能返回 0；更可能是第 5 次 `ml_io_map` 映射路径 fault 或写屏 VA 异常），或者返回后短暂窗口内外部看门狗/异常复位刚好发生在绘制完成前；
    - **点 B（`arm_vm_init` 尾声侧）**：`b1(5)` 画完后到 `arm_vm_init` 返回之间只有 `enable_preemption()`（`:2409`）与栈恢复/返回指令 —— 若 `preemption_count` 在此前被意外减到 0，`enable_preemption` 触发 `Preemption count underflow` panic；或栈帧损坏导致 `ret` 跳到非法地址，根本走不到 `arm_init.c:676`。
  - 注意严格逻辑措辞：**当 `b1(5)` 亮而 `bar_io(5)` 灭时，屏幕证据本身不能 100% 证明“`arm_vm_init` 已正常返回”** —— 因为 `b1(5)` 在 `enable_preemption()` 和函数返回**之前**。若已确认 `arm_vm_init` 返回（例如通过后续日志/外部断点/或下面判据 2 的返回后复用 VA 标记点亮），`band0 idx5` 仍未亮，则说明 `bar_io(5)` 这次 `ml_io_map`/绘制在返回之后被跳过（`va == 0`）或画到了别处；若 `b1(5)` 亮且 `band0 idx5` 灭而无人证明返回，则统计上点 B（未返回）与点 A（返回了但 `bar_io(5)` 未画成）都需要用判据 2 区分。

**判据 2（下一次最小单变量插桩建议，仅文本提案，不在本卡落地代码）：**
利用 `raphael_arm_init_bar_impl` 现成的 `band1` 未用格 **`idx6`/`idx7`**（helper 本身接受 `0 <= idx <= 7`，guard `core/0007:33` 明确放行，band1 `idx6` 对应 `x = 810..920` 不与其他格重叠）和**缓存已映射 VA 复用**两个最小动作区分点 A 与点 B：
1. 在 `enable_preemption()` **之后**（`arm_vm_init` 返回前最后一条语句位置，pinned `:2409` 后）插入 `raphael_arm_vm_bar_b1_io(6)`（仍然调 `ml_io_map`）：
   - **`band1 idx6` 不亮（`b1(5)` 亮）** -> 卡点确定在 `enable_preemption()`（preemption underflow 或其内部 `kernel_preempt_check`/AST 路径）或栈帧尾声，**与 `ml_io_map` 无关**（点 B 坐实）。
   - **`band1 idx6` 亮而 `band0 idx5` 仍灭** -> `arm_vm_init` 主体连同 `enable_preemption()` 已走完，`ml_io_map` 在第 5 次调用时仍成功，问题缩小到 `arm_vm_init` `ret` 返回过程或 `arm_init.c:676` 这一次 `bar_io(5)` 绘制/显示。
2. 若需进一步分离“`ret` 返回失败”与“`bar_io(5)` 内新 `ml_io_map` 失败”：在 guard `raphael_arm_init_bar_impl` 的 `use_io_map` 分支加一个 `static vm_offset_t cached_fb_va = 0;`（仅缓存首次 `ml_io_map` 返回的 VA 后重复复用，不新增 boot-arg、不改映射参数、不增加映射次数）——`cached_fb_va` 一旦由 `b1(2)` 缓存，后续所有 `b1`/`bar_io` 都直接往已映射且已验证可写的同一 VA 写像素而不再调用 `ml_io_map`：
   - 改缓存复用后 `band0 idx5` **点亮** -> 证明 `arm_vm_init` 已正常返回，原 `band0 idx5` 灭纯粹是新一次 `ml_io_map` 调用路径的问题（点 A 坐实）；
   - 改缓存复用后 `band0 idx5` **仍灭**而 `band1 idx6`（若在 `enable_preemption` 后也改成复用缓存 VA）亮 -> 卡点在 `enable_preemption` 到 `bar_io(5)` 之间的 `ret`/栈/链接地址异常；
   - 若 `b1(2)` 本身在复用缓存 VA 后反而灭而原代码能亮，则说明 `ml_io_map` 非缓存属性与缓存属性混写或 TLB 维护存在差异，属独立发现需另立卡排查。
（以上均为单变量实验文本建议，正式实施须走任务卡与 `tools/xnu-tree` 流程，不在本卡执行。）

---

## 6. Q4：最小处置提案（仅文本，未落盘任何代码/补丁）

### 6.1 方案对比与推荐

| 方案 | 具体做法（文本建议） | 对本机 guard 后段几何/卡点的实际效果 | 利 | 弊 / 风险 |
| --- | --- | --- | --- | --- |
| **方案 A（推荐正式修复）：把 `main` 的 `T-M1-39` 补丁干净移植到 guard 观测分支** | 在 `overnight-m1-guard` 的 XNU 补丁分支上把 `main` 的 `kernel/patches/xnu-11215.81.4/core/0007-reserve-physmap-twig-alignment-padding-in-l1-range.patch` 对应的 XNU 提交 cherry-pick 进来（该补丁 diff 上下文是 pinned `arm_vm_init.c:1893,1919` 干净上下文，guard 插桩 hunk 插入在 `:1860`、`:1905` 之后及 `:1951` 附近，**:1893-1897 和 :1919-1922 原文行未被 guard 插桩改动**，只有行号偏移），经 `tools/xnu-tree export` 导出并重编号为 guard 的 `core/0008-...`（或合入观测分支正式补丁序列并把插桩顺延编号，遵循 AGENTS §5 在 xnu-tree 内改原提交而非手改 hunk），同步更新 `series` 与 `.license`，跑 `xnu-tree verify` + kernel CI 后 RAM-only 验证 | 使 `physmap_end` 加 `0x10000000`（256 MiB）且 `physmap_l1_entries` 分子同步加 pad；本机 `R` 下 `l1` 与 `physmap_base` **完全不变**（仍 1 槽、同一起点），但 `:1637` 断言在**所有**页对齐 slide 恒成立，消除 `physmap_end`/`lgPhysMapEnd` 边界不一致 | 正式修复、与 `main` 几何完全收敛、不引入诊断开关、不偏离上游语义；对 DEVELOPMENT/`mach_assert` 也安全；顺带消除模型证明的 `l1>=2` 跨槽 PTOV 末端风险 | 需要一轮补丁树 verify 与内核 CI 重编；属于与 `T-M1-42` 不同的变量，按单变量原则**不要和 `random-seed` 修复混在同一轮验证里**，应排在 `early_random` 真机跨过之后单独验证 |
| **方案 B（临时单变量诊断）：临时固定 `physmap_slide = 0`** | 在 guard 临时插桩树中把 `:1903` `early_random() & MASK & ~PAGE_MASK` 临时改为 `0`（或临时返回 0 固定 slide 的诊断改动） | `slide=0` 恰是 32 个安全 slide 之一（`last_va_end == physmap_end`，余量 0），确实绕过 `:1637` 越界与 twig 对齐尾段；同时 `b2(1)` 位置仍可用于探测 `early_random()` —— **注意：如果只改 `physmap_slide` 的 mask/常数赋值而不让 `early_random()` 不被调用（如改成 `(void)early_random(); slide = 0` 或直接删掉 `early_random()` 调用），两者行为完全不同！** 若保留 `early_random()` 调用只把结果丢弃置 0，则**仍然过不了当前 `early_random` 卡点（`b2(1)` 照旧不亮）**，对当前主线排雷没有帮助 | 若单做 `slide=0` 并保留 `early_random()` 调用，对当前卡点零收益；若连 `early_random()` 一起旁路，又混入了跳过 `T-M1-42` 的变量，无法证明 `T-M1-42` 已修好 | **不推荐**。固定 slide 是偏离上游的临时开关（违反 AGENTS 硬规则 3“一条路径，无多余开关”的长期保留风险），还会掩盖 slide 相关的 PTOV 对齐分布，且只有旁路 `early_random` 才能过 `b2(1)`，干扰归因 |
| **方案 C（当前默认推荐路径）：不改 guard 的 physmap 几何，先单变量推进 `T-M1-42` 跨过 `early_random`** | guard 保持现有插桩与无 pad 上游 `physmap_end` 不变，仅合入 `T-M1-42` 的 `random-seed` 修复做单次 RAM-only 验证，按 §5.2 色带表观测 | 模型已证明：本机 `R` 与 `RELEASE` 配置下，无 pad **不会**在 PTOV/`init_ptpages` 阶段触发 panic 或越 `VM_MIN`，因此不会污染 `T-M1-42` 之后 `b2(1)..b2(7)`、`b1(2..5)` 的色带判读 | 严格单变量（只改 `random-seed` 相关变量）、不改插桩几何、最快验证主线后段；避免多变量叠加导致卡点后移时无法归因 | `physmap_end` 与 `ptov_table` 尾部窗口边界仍存在最大约 32 MiB 的已知契约偏差（`physmap_end` 偏小），后续 `bsd_init`/`machine_init` 若因 `physmap_end` 消费者出现边界异常需能回溯到本报告；若后续切 `mach_assert` 构建则必须先合方案 A |

**一句话结论**：先用方案 C 单变量跨过 `early_random` 并读本卡色带表；待 `early_random` 验证通过后（或在计划切 `mach_assert` 之前），按方案 A 把 `main` 的 `T-M1-39` 正式补丁干净合入观测分支序列，不建议用 `physmap_slide=0` 做长期或交叉验证。

---

## 7. 模型测试说明与双实现验证覆盖

文件：`tests/test_arm_vm_init_mmu_model.py`（纯标准库 `unittest`，只读仓库内相对路径文件 `Path(__file__).resolve().parents[1]`，不读网络、`/tmp` 或仓库外文件，实测约 2.3 s）。

1. **双实现互验（两套独立算法，非同一函数包壳）**：
   - `closed_form_window`：用移位/取模闭式公式计算 `physmap_l1_entries`、`base_unslid`、`physmap_base`、`physmap_end`、`ROUND_L1(physmap_end)`、L1 覆盖槽数与区间、两条 PTOV 条目的解析对齐增量 `pad0 = (gphys_base - pb) & TWIG_OFFMASK` / `pad1 = (top - va0_end) & TWIG_OFFMASK`；
   - `slot_step_window`：直接步进模拟 `init_ptpages` 的 `while (start < end)`、`start += L1_SIZE` 循环生成实际 `covered_l1_slots` 元组，并逐语句执行 `arm_vm_physmap_slide`（含 `ptov_index >= 8` 检查、`orig_offset`/`new_offset` 的 `<`/`>`/`ROUND_TWIG` 三分支、`round_page`）生成条目列表；
   - 互验覆盖：`R_VALUES`（含 `R` 页对齐±1、`topOfKernelData` 最小合法边界、本机 `xnu_owned_size` 邻域、64 GiB L1 跨槽阈值 `(R + pad + S)` 两侧）× `SLIDES`（`0`、页对齐边界 `±PAGE_SIZE`、32 MiB twig 边界、最大 slide `S - P`、中点 slide 等）× `with_pad` True/False × `xnu_monitor` 0/1（`xnu_monitor=1` 覆盖 `ROUND_TWIG(physmap_base)` 分支）；另对 `XNU_OWNED_SIZE` 全量 **65536** 个页对齐 slide 做双模型逐字段相等断言。
2. **`pmap_bootstrap` 后 L3 循环与 `ml_io_map` 窗口双实现**：`closed_form_l3_io_window` 闭式算 L2 槽区间集合与页对齐 bump 区间；`slot_step_l3_io_window` 步进 `:2302-2333` 双层循环和 `io_map.c`/`pmap_map_bd` 逐 16 KiB 页查 L2 槽映射，互验 `l3_page_count`、`allocated_l2_slots`、每次分配起点 `alloc_starts` 与 `all_pages_have_l3_table`/`all_above_pmap_min`；并证明 `dynamic_memory_begin = 0`（模拟 `pmap_bootstrap` 前的 `virtual_space_start = 0`）不满足 `PMAP_MIN_KERNEL_VA` 前置。
3. **参数/门控与源码锚点静态核对（7 类非永真断言）**：
   - `tomllib` 解析 `boards/raphael/board.toml` 与 `daily/debug` profile TOML 核对 `xnu_owned_size`、`dram_base` 与 `bootargs == []`；
   - 解析 `core/0001` 目标文件列表（确认不改 `arm_vm_init.c` 等关键文件）、`RAPHAEL.h` 新增行中的 16K 宏/`NO_MONITOR` 且无 `XNU_MONITOR`/KTRR/CTRR、`MASTER.arm64.raphael` 的 `KERNEL_RELEASE` 精确行无 `mach_assert`、`VM_KASAN` 不在 RELEASE、三个空桩正则匹配、`MACHINE_FLAGS_ARM64_RAPHAEL` 行内容；
   - 从 `core/0007`（`main` physmap 补丁）文本中正则提取 `physmap_align_pad`/`physmap_l1_entries`/`physmap_end` 表达式并做受限整数求值，与本模型 `with_pad=True`/`False` 结果交叉相等，同时核对 `series` 收录该补丁且不含 checkpoint-bars；
   - 用模型全量枚举算出的 `65504` 触发数与 `0x1FFC000` 最大越界去匹配 `docs/physmap-alignment-analysis.md` 文本中的对应数值，交叉验证文档与模型未漂移。
4. **5 个固定输入变异负例（全部 `assertNotEqual` 或 `assertRaises` 明确抓出）**：
   - **变异 1（漏加 `physmap_align_pad` 到 `physmap_end`）**：在 `with_pad=True` 输入 `R=0xbe000000, slide=0x4000` 下把 `physmap_end` 退回无 pad 值，测试抓出 `ptov_fits` 由 True 翻 False、越界量 > 0 且与参考布局不等；
   - **变异 2（`ROUND_L1` 误按 32 MiB twig 对齐代替 64 GiB L1 size）**：`slide = 0x4000` 时参考 `ROUND_L1` 为 `VM_MIN = 0xFFFFFE0000000000`，变异得到 `0xFFFFFDF0C0000000`，断言不相等且变小（同时保留对实际 L1 槽覆盖数相同的精确核对，不把变异后果夸大）；
   - **变异 3（slide 漏掉 `~PAGE_MASK` 页对齐掩码）**：固定 raw `0x12345678`（低 14 位非 0），变异模型不去低位掩码，与参考 `physmap_base`/整体结果 `assertNotEqual`，且 `validate_slide(mutant.slide)` 命中 `assertRaises(ValueError)`；
   - **变异 4（`init_ptpages` 循环上界误写为闭区间 `start <= end`）**：`slide=0` 时参考覆盖 L1 槽只到 `2015` 不碰 `VM_MIN`，变异多覆盖第 `2016` 槽，抓出 `covered_l1_slots` 不等且 `overlaps_kernel_l1` 由 False 变 True（撞入 `LOW_GLOBAL_BASE_ADDRESS` 槽）；
   - **变异 5（PTOV 末端包含边界 `<`/`<=` 差一）**：在 `slide=0` 恰好满足 `last_va_end == physmap_end` 的安全等号边界上，把 `<=' 改成 '<'`，抓出 `ptov_fits` 由 True 变 False 的结果差异。
5. **模型新产出的定量结论**（已在上文引用并在测试中固化）：
   - `ptov_l1_slots_covered` 的充要判据 `last_va_end <= round_l1_end`（在 `last_va_end > physmap_base` 时）经双实现矩阵逐点核对成立；
   - 本机无 pad 下 `ROUND_L1` 跨槽越界率与 `VM_MIN` 重叠率均为 0，`:1637` 断言越界率为 65504/65536；
   - 通用 `R = 0xFC0004000`（63 GiB + 16 KiB）无 pad 下 PTOV 末端超出 `ROUND_L1` 覆盖槽的 slide 数为 **2047/65536（3.1235%）**，`with_pad=True` 为 0。

---

## 8. Open-item 与只读边界声明

### 8.1 Open-item（纯主机模型未决、需真机或构建产物取证）

1. 真机实际 `boot_args.memSize`（当前用暂定 `0xbe000000`）、`topOfKernelData`（暂定 `0x81d5c000`）、`physBase/virtBase` 是否确实等于本文取值；若真机 `memSize` 显著更小使 `topOfKernelData >= physBase + memSize`，`b2(1)` 后会在 `phystokv(top)`（`:1921` -> `:387`）直接 panic。
2. `early_random()` 内部阻塞/失败根因及 `T-M1-42`（`random-seed`）真机修复效果；`physmap_slide` 真机实际取值与是否有 slide 落在 32 个安全值之一（RELEASE 下不影响是否 panic，只影响越界量是否为 0）。
3. 真机内核 Mach-O 实际 `segLOWEST`（`__PRELINK_TEXT` vmsize 是否为 0）、`segSizePLKLINKEDIT`、fileset 段布局，以及 ADT `chosen/memory-map` 下是否存在 `TrustCache`/`AuxKC`、其 `paddr` 是否在 `[gPhysBase, gPhysBase + real_phys_size)` 内并满足 `:1339`/`:1354`/`:1387` 位置关系（决定 `b2(4)` 到 `b2(5)` 是否触发非 `assert` panic）。
4. ADT 是否含 `pmap-io-ranges` 及其在 `pmap_load_io_rgns`/`pmap_compute_io_rgns` 下的解析行为（`pmap_bootstrap` 过渡区，`b2(7)` 到 `b1(2)` 之间）。
5. 外部 CI 是否保证 `PLATFORM=MacOSX`（`ARM_LARGE_MEMORY=1`）与未注入 `__ARM_KERNEL_PROTECT__`；仓内配置与链接地址证据指向该结论，本卡未重跑 macOS kernel CI 编译参数打印。
6. `hw.memsize` 是否由 ADT `/defaults` 提供从而影响 `xmaxmem`（即便非 0，只有 `xmaxmem < mem_size` 才改变 `mem_size`；默认 `0` 路径已覆盖）。
7. `l1>=2` 无 pad 跨槽覆盖分支虽已主机模型证明，但本机 `real_phys_size` 永不进入，未做真机触发（也不应为了验证它去把 RAM 尺寸伪造到 63 GiB）。
8. `arm_vm_init` 返回后 `bar_io(5)`、`bar_io(6)`、`bar_io(7)` 之间（`serial_init`、`PE_create_console`、`PE_init_printf`、`cpu_machine_idle_init`、`PE_init_platform(TRUE)`、`ml_map_cpu_pio` 等，`arm_init.c:568-715`）不属于本卡 `arm_vm_init` 后段范围，其故障判读需结合后续 `bar_io(6/7)` 色带另行取证。

### 8.2 只读边界声明

- 本卡只新建 `docs/arm-vm-init-mmu-analysis.md` 与 `tests/test_arm_vm_init_mmu_model.py` 两个文件；既有文件零修改、零删除。
- 未运行 `tools/xnu-tree`（含 sync/export/verify），未 checkout/fetch/gc bare 仓（仅 `git --git-dir=<xnu-bare> show/grep`），未写或修改 guard worktree 及任何其他 worktree/主仓文件。
- 未接触手机、未调用 `tools/device`、`fastboot`、`adb` 或队列，未绑定 UDP 5140，未合并 `main`、未 push。

### 7.1 本卡执行的主机验证结果与证据归档

- 干净系统环境（`env -i PATH=... HOME=<home> TMPDIR=/tmp LANG=C.UTF-8 LC_ALL=C.UTF-8`，两文件先显式 `git add`）：
  - `./tools/check`：`check: OK`，`1056 tests across 82 modules`（基线 1034 tests / 81 modules + 本卡 22 tests / 1 module）；
  - `python3 -m unittest -v tests.test_arm_vm_init_mmu_model`：`Ran 22 tests`，`OK`（< 5 s）；
  - `python3 tools/tasks validate --check-board`：`tasks: OK (97 cards, board in sync)`。
- 主仓 `tools/evidence`（先 `--help` 确认 `--evidence-dir` 为父目录参数）只读 `--check`：退出码 0，保持基线 2 条历史 warning（`2026-12-30-tm1-34-xnu-start-markers` 的 date 差与 `2026-12-31-tm1-35-baremetal-xnu-config` 的 topic 差），无新增 warning 或 error。
- 证据归档（仓库外，按项目约定目录）：`调试记录/2027-01-01-arm-vm-init-mmu-analysis/`（`README.md`、`结论.md`、脱敏 `commands.txt`、`evidence.json`、`logs/` 含上述测试与 evidence 输出日志及 pinned 源码/guard 插桩行号摘录）。
