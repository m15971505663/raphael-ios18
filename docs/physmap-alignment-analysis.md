# T-M1-PRE-02 — PRE-MORTEM B1 physmap 对齐越界风险主机证明/证伪

- **任务**：`T-M1-PRE-02`（PRE-MORTEM B1：`osfmk/arm64/arm_vm_init.c` 在
  `ARM_LARGE_MEMORY && !XNU_MONITOR` 下缺少 `PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE`
  对齐 padding 的主机证明/证伪模型；纯分析，不改 XNU/board.toml/配置）
- **基线 pin**：`pins/xnu.toml [xnu] commit d4514f0bc1d3f944c22d92e68b646ac3fb40d452`
  （`xnu-11215.81.4`）。本文所有上游文件行号均指该 pin；本仓新增/修改的
  `config/MASTER.arm64.raphael`、`pexpert/pexpert/arm64/RAPHAEL.h`、
  `pexpert/pexpert/arm64/board_config.h` 行号指 `core/0001` 补丁应用后的行号。
- **只读取证方式**：`git --git-dir=<xnu-cache> show <pin>:<path>` 与
  `git --git-dir=<xnu-cache> grep -n ... <pin> -- osfmk config makedefs pexpert`；
  未 checkout、未 fetch、未运行 `tools/xnu-tree sync/export/verify`、未写 bare 仓。
- **模型/测试**：`tests/test_physmap_padding_model.py`（双实现互验 + 全量 slide
  枚举 + 4 个建模变异负例）。

---

## 1. 结论摘要（判决分支与数值）

**判决：三分支中的 (1) —— 确认在 RAPHAEL 配置下存在真实边界缺陷，`temp_ptov_table`
末条目结束 VA 会越出 `physmap_end`，源码 `arm_vm_init.c:1637` 的断言条件对绝大多数
slide 不成立。**

- **RAPHAEL 有效配置**：16 KiB 页（`__ARM_16K_PG__=1`），`ARM_LARGE_MEMORY=1`，
  `XNU_MONITOR=0`（未定义），`KASAN=0`。当前内核 CI 为 `RELEASE`，不含
  `mach_assert`，故 `osfmk/kern/assert.h:155` 把 `assert()` 编译为空操作；
  **DEVELOPMENT/DEBUG（含 `mach_assert`）会在第 1637 行 panic**。RELEASE 下
  虽不在该行 panic，`arm_vm_physmap_slide()` 仍会实际建立越过 `physmap_end`
  的 physmap 映射，且 `physmap_base/physmap_end` 被 `copyio.c`、`pmap.c`、
  `lowmem_vectors.c`、`sk_core.c` 等后继消费者当作有效窗口边界使用，属真实
  边界缺陷，不能因 RELEASE 断言被裁掉而忽略。
- **精确通用条件**（RAPHAEL 页对齐 boot 几何、`gPhysBase` 按 32 MiB 对齐）：
  令 `G = (topOfKernelData - gPhysBase) - round_page(segLOWEST - gVirtBase)`。
  - 对**所有**页对齐 slide 安全 ⇔ **`G >= ARM_TT_TWIG_SIZE`（32 MiB）**；
  - 当 `G < 32 MiB`（设 `G = q*32 MiB + e`，`q=0`）时，对所有 `pad0 > r`
    （`r = (gPhysBase + real_phys_size) mod PAGE_SIZE`，实例中 `r=0`）触发越界；
    16 KiB 页粒度下 `pad0 ∈ {0, 16 KiB, ..., 32 MiB-16 KiB}`，所以 65536 个
    页对齐 slide 中只有 32 个（`slide ≡ gPhysBase (mod 32 MiB)`，即 32 MiB 的
    整数倍）通过，其余 **65504 / 65536** 触发；与 `real_phys_size` 大小无关
    （只通过低页位 `r` 影响常数项；`l1_entries` 的 64 GiB 槽变化因
    `VM_MIN_KERNEL_ADDRESS`/`L1_SIZE` 都是 32 MiB 的整数倍而不改变 `pad0`）。
- **retry-10 本机暂定几何数值**（`gPhysBase=0x80000000`、`gVirtBase=0xfffffe0006000000`、
  `segLOWEST=kernel_text=0xfffffe0007004000`、`topOfKernelData=0x81d5c000`、
  `real_phys_size=xnu_owned_size=0xbe000000`）：
  - `K0 = round_page(segLOWEST - gVirtBase) = 0x1004000`；
  - `G = (0x81d5c000 - 0x80000000) - 0x1004000 = 0xD58000`（13.34375 MiB
    = 854 页 < 32 MiB，因此 `q=0`）；
  - `physmap_l1_entries = ((0xbe000000 + 0x40000000) >> 36) + 1 = 1`；
  - `physmap_end = physmap_base + 0xbe000000`，`physmap_base_unslid =
    0xfffffdf000000000`；
  - **全量枚举 65536 个页对齐 slide**：触发 **65504**、安全 **32**（仅
    `slide = k * 0x2000000, k=0..31`）；最大越界 **0x1FFC000 = 33,538,048 B
    （31.984 MiB）**，最小正越界 **0x4000 = 16,384 B**；
  - 具体反例 `slide = 0x4000`：`physmap_base=0xfffffdf000004000`、
    `physmap_end=0xfffffdf0be004000`，末条目结束
    `last_va_end=0xfffffdf0c0000000`，`overflow = 0x1FFC000`；
  - 安全例 `slide = 0`：`last_va_end == physmap_end == 0xfffffdf0be000000`，
    余量 0（断言 `<=` 恰好成立）；`slide = 0x2000000` 同样余量 0；
  - 越界仅越出 `physmap_end`，越界后的映射仍在本 L1 槽预留空间内：全量枚举
    最大 `last_va_end = 0xfffffdf0fe000000 = VM_MIN_KERNEL_ADDRESS -
    0xF02000000`（约 60 GiB 余量），不会撞入 `VM_MIN_KERNEL_ADDRESS` 以上的
    kernel/low-global L1 槽（证明见 §4.4）。
- **本机暂定值 vs 通用结论**：retry-10 采用 `board.toml [memory].xnu_owned_size =
  0xbe000000`（来源 `docs/ARCHITECTURE.md` A.1，仍是待真机复测的暂定值）。
  上述 65504/65536 及 `G=0xD58000` 基于 retry-10 已记录布局
  （`kernel_base=0x81004000`、`virtBase=0xfffffe0006000000`、
  `topOfKernelData=0x81d5c000`、`kernel __TEXT=0xfffffe0007004000`）。
  通用公式只依赖 `G`（以及 `r`），不依赖 `real_phys_size` 的具体大小：只要真机
  bootloader 的内存窗口仍保持该 `segLOWEST/topOfKernelData/virtBase/physBase`
  关系且 `real_phys_size` 为页对齐，换成任意合法 `real_phys_size` 仍为
  `G=0xD58000 < 32 MiB`，缺陷同样触发；若真机 `topOfKernelData` 或其他段布局
  使 `G >= 32 MiB`，则由 §4.2 判据自动安全。

---

## 2. 配置宏与常量取证（文件 + 行号）

| 符号 | RAPHAEL 有效值 | 出处与说明 |
| --- | --- | --- |
| `__ARM_16K_PG__` | `1` | `pexpert/pexpert/arm64/RAPHAEL.h:50`（本仓 `core/0001` 新增文件）；`board_config.h:240-257` 的 `ARM64_BOARD_CONFIG_RAPHAEL` 分支包含该头。`__ARM64_PMAP_SUBPAGE_L1__` 在 `RAPHAEL.h:51` 被 `#undef`。 |
| `ARM_PGSHIFT` / `ARM_PGBYTES` / `ARM_PGMASK` | `14` / `0x4000` / `0x3fff` | `osfmk/arm64/proc_reg.h:1233-1239`（`#ifdef __ARM_16K_PG__`）。 |
| `PAGE_SHIFT` / `PAGE_SIZE` / `PAGE_MASK` | `14` / `0x4000` / `0x3fff` | `osfmk/mach/arm/vm_param.h:62,67-73`；`KERNEL_PRIVATE && __ARM_16K_PG__` 时 `PAGE_SHIFT=ARM_PGSHIFT`、`PAGE_SIZE=(1<<PAGE_SHIFT)`、`PAGE_MASK=PAGE_SIZE-1`。 |
| `ARM_TT_L1_SHIFT` / `ARM_TT_L1_SIZE` / `ARM_TT_L1_OFFMASK` | `36` / `0x1000000000` (64 GiB) / `0xFFFFFFFFF` | `osfmk/arm64/proc_reg.h:1282-1284,1378-1381`（16K 分支）。 |
| `ARM_TT_TWIG_SIZE` / `ARM_TT_TWIG_OFFMASK` | `0x02000000` (32 MiB) / `0x1FFFFFF` | `osfmk/arm64/proc_reg.h:1332-1334,1384,1436-1437`：`ARM_TT_TWIG_SIZE = ARM_TT_L2_SIZE`；16K L2 块大小 `ARM_16K_TT_L2_SIZE = 0x02000000`、位移 25。 |
| `PTOV_TABLE_SIZE` | `8` | `osfmk/arm64/arm_vm_init.c:369`；全局 `ptov_table[PTOV_TABLE_SIZE]` 见 `:371`，`temp_ptov_table[PTOV_TABLE_SIZE]` 见 `:1553,:1624`。 |
| `ARM64_PHYSMAP_SLIDE_RANGE` / `ARM64_PHYSMAP_SLIDE_MASK` | `1 << 30` (1 GiB) / `0x3FFFFFFF` | `osfmk/arm64/arm_vm_init.c:1844-1845`。 |
| `VM_MIN_KERNEL_ADDRESS` | `0xFFFFFE0000000000` | `osfmk/mach/arm/vm_param.h:206,220-226`（`XNU_KERNEL_PRIVATE && ARM_LARGE_MEMORY`，`0ULL - TiB(2)`）。 |
| `ARM_LARGE_MEMORY` | `1`（`-DARM_LARGE_MEMORY=1`） | 上游 pin `makedefs/MakeInc.def:349`（默认 `-UARM_LARGE_MEMORY`）、`:353-358`（`ifneq ($(filter $(PLATFORM),MacOSX),)` → `LARGE_MEMORY_DEFINE=-DARM_LARGE_MEMORY=1`）、`:361-363`（`CFLAGS_ARM64` 含 `$(LARGE_MEMORY_DEFINE)`）；打 `core/0001` 后因前面新增 7 行整体下移 +7（行 356、360-365、368-370），语义不变。`PLATFORM=MacOSX` 由 `makedefs/MakeInc.cmd:120,146-150` 从 `SDKROOT=macosx` 推导；pin 的 `darwin-xnu-build` `663906528d1c...` `build.sh` 固定 `SDKROOT=macosx`（本仓 `docs/IPHONEOS-BASELINE-REVIEW.md:41-43` 记录，`pins/xnu.toml [config] machine_config=RAPHAEL`）。补丁 `core/0001` 仅新增 `MACHINE_FLAGS_ARM64_RAPHAEL`（`makedefs/MakeInc.def:87` patched）与 `RAPHAEL` 支持列表，不改上述 `PLATFORM` 判定。 |
| `XNU_MONITOR` | 未定义（`#if XNU_MONITOR` = 0） | `pexpert/pexpert/arm64/board_config.h:40,63,95,107,121,144,169,204,227` 只在 T6000/T6020/T8101/T8103/T8112/T8122:T8130/T6030/T6031 的 SoC 分支定义；`board_config.h:240-257` 的 RAPHAEL 分支与 `RAPHAEL.h:45-57` 均未定义；`RAPHAEL.h:6-9,11-12` 注释明确无 Apple EL3 monitor。`arm_vm_init.c:1544,1908,1935` 的 `#if XNU_MONITOR` 因此取 0。 |
| `KASAN` | `0` | `config/MASTER.arm64.raphael:33,99,106-128`（`RELEASE = [ ... KERNEL_RELEASE ... ]`，无 `config_kasan`/`KASAN` 配置）；`arm_vm_init.c:1865-1869` 取 `real_phys_size = args->memSize`，`:1996-2000` 取 `real_avail_end = avail_end = gPhysBase + mem_size`。 |
| `MACH_ASSERT` / `assert` | CI RELEASE：`0`（无 `mach_assert`）；DEVELOPMENT/DEBUG：`1` | `config/MASTER:592-596` 定义 `options MACH_ASSERT # <mach_assert>`；`config/MASTER.arm64.raphael:33` `KERNEL_RELEASE = [ KERNEL_BASE ]`，`:34` `KERNEL_DEV = [ KERNEL_BASE development mach_assert ... ]`（`SETUP/config/doconf:222-266` 解析这些 `# NAME = [...]` 列表）；`osfmk/kern/assert.h:94-97`（`#if MACH_ASSERT` 展开 `assert` 为 `Assert`）与 `:153-157`（否则 `#define assert(ex) ((void)0)`）；CI `KERNEL_CONFIG=RELEASE` 见 `.github/workflows/kernel.yml:37` 与 `pins/xnu.toml:83`。 |

### 2.1 `config/MASTER.arm64.raphael` 与 RAPHAEL 头文件来源

- `config/MASTER.arm64.raphael` 不是 pinned 上游文件；由本仓
  `kernel/patches/xnu-11215.81.4/core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch`
  以新文件方式加入（patch 中 `diff --git a/config/MASTER.arm64.raphael`，
  hunk `@@ -0,0 +1,128 @@`），内容从 `config/MASTER.arm64.MacOSX` 逐项派生，
  增加 `nos_arm_asm`、`nos_arm_pmap`、`raphael_hfs`，清空 `CPU_COUNTERS_BASE`/
  `PARAVIRT_BASE`；它与 `MASTER`、`MASTER.arm64` 一起由 `doconf` 处理
  （`SETUP/config/doconf:176-199,222-266`）。实际 `options`（`CONFIG_KERNEL_INTEGRITY`
  等）见补丁后新文件第 106-128 行；`mach_assert` 只出现在 `KERNEL_DEV`/`KERNEL_DEBUG`
  配置列表中（新文件第 34 行），不在 `KERNEL_RELEASE`（第 33 行）。
- `pexpert/pexpert/arm64/RAPHAEL.h`（`core/0001` 新文件 59 行）在
  `RAPHAEL.h:45-57` 定义 `RAPHAEL=1`、`NO_MONITOR=1`、`NO_ECORE=1`、
  `__ARM_PAN_AVAILABLE__=1`、`ARM_ARCH_TIMER`、`__ARM_16K_PG__=1`，并
  `#undef __ARM64_PMAP_SUBPAGE_L1__`；没有 `XNU_MONITOR`/`PMAP_CS`。
- `pexpert/pexpert/arm64/board_config.h`（应用 `core/0001` 后 240-257 行）
  在 `#ifdef ARM64_BOARD_CONFIG_RAPHAEL` 中只 `#include <pexpert/arm64/RAPHAEL.h>`
  并定义 `MAX_L2_CLINE=6`、`MAX_CPUS=8`、`MAX_CPU_CLUSTERS=2`、`CORE_NCTRS=2`；
  未定义 `XNU_MONITOR`。
- `makedefs/MakeInc.def` 在应用 `core/0001` 后新增
  `SUPPORTED_ARM64_MACHINE_CONFIGS += RAPHAEL` 与
  `MACHINE_FLAGS_ARM64_RAPHAEL = -DARM64_BOARD_CONFIG_RAPHAEL -mcpu=cortex-a76 ...`
  （补丁后 `:32` 与 `:87`）；kernel CI 用 `MACHINE_CONFIG=RAPHAEL`、`ARCH_CONFIG=ARM64`、
  `KERNEL_CONFIG=RELEASE`（`.github/workflows/kernel.yml:36-40`）。

### 2.2 本仓补丁对 `arm_vm_init.c` 相关段的影响核对

- `kernel/patches/xnu-11215.81.4/series` 共 7 个补丁：`link/0001`、`core/0001`～
  `core/0006`。逐一检查 `grep -n '^diff --git'` 与 `grep -rn arm_vm_init kernel/patches`：
  - **没有任何补丁修改 `osfmk/arm64/arm_vm_init.c`**（不存在
    `diff --git a/osfmk/arm64/arm_vm_init.c`）；
  - `core/0001` 只修改 `osfmk/arm/arm_init.c`（在 `arm_init()` 中、`arm_vm_init()`
    调用前后加入外力 bringup 与阶段 marker），未改 `arm_vm_init.c` 的函数体；
  - `core/0004` 只修改 `bsd/kern/bsd_init.c`，其 commit message 中提到
    `arm_vm_init` 仅是说明文字；
  - `kernel/patches/xnu-11215.81.4/core/0001-...patch:85` 的引用
    `osfmk/arm64/arm_vm_init.c:2182` 是注释/文档行号锚点，不是 diff hunk。
- 因此 §4 引用的 pinned `arm_vm_init.c` 行号（1513-1542、1621-1644、
  1863-1927、1993-2000、2017、2179）在本仓打补丁后的有效源码中**行号与内容
  均保持不变**；模型可直接按 upstream pin 行号复核，无需临时打补丁 clone。

---

## 3. 关键源码事实（pinned 行号）

- `osfmk/arm64/arm_vm_init.c:369`：`#define PTOV_TABLE_SIZE 8`。
- `osfmk/arm64/arm_vm_init.c:363-367`：`ptov_table_entry { pa, va, len }`。
- `osfmk/arm64/arm_vm_init.c:1844-1845`：
  `ARM64_PHYSMAP_SLIDE_RANGE = 1ULL << 30`、`ARM64_PHYSMAP_SLIDE_MASK = RANGE - 1`。
- `osfmk/arm64/arm_vm_init.c:1863-1869`：`gVirtBase = args->virtBase`、
  `gPhysBase = args->physBase`、`real_phys_size = args->memSize`（KASAN 关闭时）。
- `osfmk/arm64/arm_vm_init.c:1879`：
  `gPhysSize = mem_size = ((gPhysBase + args->memSize) & ~PAGE_MASK) - gPhysBase;`
- `osfmk/arm64/arm_vm_init.c:1895-1900`：
  `physmap_l1_entries = ((real_phys_size + ARM64_PHYSMAP_SLIDE_RANGE) >> ARM_TT_L1_SHIFT) + 1;`
  `physmap_base = VM_MIN_KERNEL_ADDRESS - (physmap_l1_entries << ARM_TT_L1_SHIFT);`
- `osfmk/arm64/arm_vm_init.c:1903-1906`：
  `physmap_slide = early_random() & ARM64_PHYSMAP_SLIDE_MASK & ~((uint64_t)PAGE_MASK);`
  `assert(physmap_slide < ARM64_PHYSMAP_SLIDE_RANGE); physmap_base += physmap_slide;`
- `osfmk/arm64/arm_vm_init.c:1908-1927`：`XNU_MONITOR` 与 `!XNU_MONITOR`、
  `ARM_LARGE_MEMORY` 与 `!ARM_LARGE_MEMORY` 四分支：
  - `#if XNU_MONITOR`：`physmap_base = ROUND_TWIG(physmap_base)`；`ARM_LARGE_MEMORY`
    时 `static_memory_end = phystokv(args->topOfKernelData)`；`physmap_end =
    physmap_base + real_phys_size`。
  - `#else` + `#if defined(ARM_LARGE_MEMORY)`（**RAPHAEL 走此分支**）：
    `static_memory_end = phystokv(args->topOfKernelData);`
    `physmap_end = physmap_base + real_phys_size;`（**无 padding**）
  - `#else`（`!XNU_MONITOR && !ARM_LARGE_MEMORY`）：
    `static_memory_end = physmap_base + mem_size + (PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE); // worst possible case for block alignment`
    `physmap_end = physmap_base + real_phys_size + (PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE);`
- `osfmk/arm64/arm_vm_init.c:1993-2000`：`avail_end = gPhysBase + mem_size`，
  `assert(!(avail_end & PAGE_MASK))`；KASAN 关闭时 `real_avail_end = avail_end`。
- `osfmk/arm64/arm_vm_init.c:2017`：
  `init_ptpages(cpu_tte, physmap_base, ROUND_L1(physmap_end), TRUE, ARM_DYNAMIC_TABLE_XN | ...);`
- `osfmk/arm64/arm_vm_init.c:2179`：`arm_vm_physmap_init(args);`（在
  `real_avail_end`/`avail_end` 设置及 page-table 初始化之后调用）。
- `osfmk/arm64/arm_vm_init.c:1264-1283`（`arm_vm_prot_init`）：`segLOWESTTEXT =
  min(segPRELINKTEXTB（仅当 segSizePRELINKTEXT 非 0）, segTEXTB)`，随后
  `segLOWEST = segLOWESTTEXT`。retry-10 kernel Mach-O 的 `__PRELINK_TEXT`
  segment 是 `mapped=false, vmsize=0, filesize=0` 的 metadata（见
  `boot/device/README.md` 对 `__PRELINK_*` 的零 vmsize 说明及 retry-10
  manifest 段表），因此 `segSizePRELINKTEXT=0`，`segLOWEST = segTEXTB =
  __TEXT vmaddr = 0xfffffe0007004000`。

### 3.1 控制流复述（中文伪代码，附行号）

```text
arm_vm_init(memory_size, args):                         [arm_vm_init.c:1848-...]
  gVirtBase = args->virtBase; gPhysBase = args->physBase;
  real_phys_size = args->memSize;                       // KASAN=0 :1868
  mem_size = ((gPhysBase + args->memSize) & ~PAGE_MASK) - gPhysBase; // :1879
  // RAPHAEL 分支：ARM_LARGE_MEMORY=1, XNU_MONITOR=0
  physmap_l1_entries = ((real_phys_size + 1 GiB) >> 36) + 1;        // :1896
  physmap_base0 = VM_MIN_KERNEL_ADDRESS - (physmap_l1_entries << 36); // :1897
  slide = early_random() & 0x3FFFFFFF & ~0x3FFF;       // :1903
  assert(slide < 1 GiB);                                // :1904
  physmap_base = physmap_base0 + slide;                 // :1906
  // !XNU_MONITOR && ARM_LARGE_MEMORY:
  static_memory_end = phystokv(args->topOfKernelData);  // :1921
  physmap_end = physmap_base + real_phys_size;          // :1922
  ...
  avail_end = gPhysBase + mem_size; assert(!(avail_end & PAGE_MASK)); // :1993-1994
  real_avail_end = avail_end;                           // :1999 (KASAN=0)
  init_ptpages(cpu_tte, physmap_base, ROUND_L1(physmap_end), TRUE, ...); // :2017
  ...
  arm_vm_physmap_init(args);                            // :2179
```

```text
arm_vm_physmap_init(args):                              [arm_vm_init.c:1621-1644, !XNU_MONITOR]
  ptov_table_entry temp_ptov_table[PTOV_TABLE_SIZE]; bzero(...); // :1624-1625
  arm_vm_physmap_slide(temp, gVirtBase, segLOWEST - gVirtBase,
      AP_RWNA, ALLOW_BLOCK | ALLOW_HINT);               // :1628-1629
  arm_vm_page_granular_RWNX(end_kern,
      phystokv(args->topOfKernelData) - end_kern,
      ALLOW_BLOCK | ALLOW_HINT);                        // :1631-1632 (不写 PTOV 条目)
  arm_vm_physmap_slide(temp, args->topOfKernelData - gPhysBase + gVirtBase,
      real_avail_end - args->topOfKernelData,
      AP_RWNA, ALLOW_BLOCK | ALLOW_HINT);               // :1634-1635
  assert(temp_ptov_table[ptov_index - 1].va +
         temp_ptov_table[ptov_index - 1].len <= physmap_end); // :1637
  qsort(...); memcpy(ptov_table, temp_ptov_table, ...); // :1641-1643
```

```text
arm_vm_physmap_slide(temp, orig_va, len, pte_prot_APX, granule): [arm_vm_init.c:1513-1542]
  if ptov_index >= PTOV_TABLE_SIZE: panic(...);         // :1517-1520
  assert((orig_va & ARM_PGMASK) == 0);                  // :1521
  pa = orig_va - gVirtBase + gPhysBase;                 // :1522
  if ptov_index == 0: va = physmap_base;                // :1523-1524
  else: va = prev.va + prev.len;                        // :1526
  if granule & ARM64_GRANULE_ALLOW_BLOCK:               // :1528（本路径两个调用都带 ALLOW_BLOCK）
      orig_offset = pa & ARM_TT_TWIG_OFFMASK;           // :1529
      new_offset  = va & ARM_TT_TWIG_OFFMASK;          // :1530
      if new_offset < orig_offset:
          va += orig_offset - new_offset;               // :1531-1532
      else if new_offset > orig_offset:
          va = ROUND_TWIG(va) + orig_offset;            // :1533-1534（最多加一个 TWIG）
  assert((va & ARM_PGMASK) == 0);                       // :1537
  temp[ptov_index] = { pa, va, round_page(len) };       // :1538-1540
  ++ptov_index;                                         // :1541
```

说明：

- `XNU_MONITOR=1` 的 `arm_vm_physmap_init`（`:1550-1617`）遍历多个内核段且每段
  `granule=0`（无 block 对齐分支，`:1562-1606`），不在 RAPHAEL 编译路径中；
  `:1610` 的 assert 属于该分支。
- `!XNU_MONITOR` 分支只生成 **2 个** PTOV 条目：条目 0 覆盖
  `[gPhysBase, gPhysBase + (segLOWEST-gVirtBase))`（round_page），条目 1 覆盖
  `[topOfKernelData, real_avail_end)`；中间 `[segLOWEST, topOfKernelData)` 由
  `arm_vm_page_granular_RWNX` 与预存页表处理，不进入 `temp_ptov_table`。
- `arm_vm_physmap_slide` 自身在 `ptov_index >= 8` 时才 panic；本路径
  `ptov_index` 最终仅 2，不触及表容量，问题在 `physmap_end` 窗口边界。

---

## 4. 数学推导

设：

- `P = PAGE_SIZE = 0x4000`（16 KiB），`T = ARM_TT_TWIG_SIZE = 0x2000000`（32 MiB），
  `L1 = ARM_TT_L1_SIZE = 0x1000000000`（64 GiB），`S = ARM64_PHYSMAP_SLIDE_RANGE
  = 0x40000000`（1 GiB），`V = VM_MIN_KERNEL_ADDRESS = 0xfffffe0000000000`。
- `R = real_phys_size = args->memSize`（KASAN=0）。
- `A = ((gPhysBase + R) & ~PAGE_MASK) - gPhysBase`（`mem_size`），
  `r = R - A`（真实 `real_phys_size` 若未页对齐，被 round-down 掉的尾字节；
  `gPhysBase` 页对齐时 `r = R mod P`）。
- `T1 = topOfKernelData - gPhysBase`（`topOfKernelData` 为物理地址，页对齐）。
- `K0 = round_page(segLOWEST - gVirtBase)`。
- `G = T1 - K0`（= `topOfKernelData - gPhysBase - K0`，即条目 0 与条目 1 之间
  未进 PTOV 的物理区间大小；`segSizePRELINKTEXT=0` 时 `K0 = kernel_text -
  gVirtBase`、`G = topOfKernelData - kernel_text`）。
- `l1 = ((R + S) >> 36) + 1`；`pb0 = V - (l1 << 36)`；`slide` 取自
  `{0, P, 2P, ..., S - P}`（共 `S/P = 65536` 个值）；`pb = pb0 + slide`；
  `pe = pb + R = physmap_end`。

### 4.1 两条 PTOV 条目的 VA 与 padding

由于 `V` 与 `L1` 都是 `T` 的整数倍（`V ≡ 0 mod T`、`1<<36 = 2048 * T`），
`pb0 ≡ 0 (mod T)`；`gPhysBase` 按 T 对齐（RAPHAEL `0x80000000` 是 64*T），但
下面保留一般 `pb0` 的写法。

- **条目 0**（`orig_va = gVirtBase`，`pa0 = gPhysBase`，长度 `K0`）：
  初始 `va = pb`，`orig_offset0 = gPhysBase mod T`，`new_offset0 = pb mod T`。
  `arm_vm_physmap_slide:1531-1535` 正好把 `va` 提升到 >= `pb` 且
  `va ≡ gPhysBase (mod T)` 的最小值，即
  `va0 = pb + pad0`，
  `pad0 = (gPhysBase - pb) mod T = (gPhysBase - pb0 - slide) mod T ∈
  {0, P, 2P, ..., T-P}`（所有输入按 P 对齐；`pad0` 是 P 的倍数）。
  在 `pb0 ≡ 0 mod T` 时 `pad0 = (gPhysBase - slide) mod T`。
  `len0 = K0`。

- **条目 1**（`orig_va = topOfKernelData - gPhysBase + gVirtBase`，`pa1 = topOfKernelData`，
  长度 `real_avail_end - topOfKernelData`）：
  初始 `va = va0 + K0`。因为 `va0 ≡ gPhysBase (mod T)`、`pa1 = gPhysBase + T1`，
  对齐后的 padding 为
  `pad1 = (pa1 - (va0 + K0)) mod T = (T1 - K0) mod T = G mod T ∈
  {0, P, ..., T-P}`；
  `va1 = va0 + K0 + pad1`；
  `len1 = round_page(gPhysBase + A - topOfKernelData) = A - T1`
  （`gPhysBase + A` 与 `topOfKernelData` 均页对齐且窗口合法时 `A >= T1`）。

- **末条目结束**：
  `last_end = va1 + len1 = pb + pad0 + K0 + (G mod T) + (A - T1)`。
  又有 `R = A + r`、`G = q*T + (G mod T)`（`q = floor(G / T)`），且
  `pe = pb + R`，故

  ```
  overflow := last_end - physmap_end = last_end - pe
            = pad0 + (G mod T) - G - r
            = pad0 - q * T - r
  ```

  断言 `arm_vm_init.c:1637` 的括号内条件等价于 `overflow <= 0`，即
  **`pad0 <= q * T + r`**。

### 4.2 完备判决

由于 `slide` 以 `P` 为步长遍历 `[0, S) = [0, 32*T)`，`pad0 = (gPhysBase - slide) mod T`
以 `P` 为步长遍历全部 `T/P = 2048` 个 twig 内页偏移，且每个偏移在 32 个
1 GiB 周期中各出现一次：

1. **`G >= T`（`q >= 1`）**：
   `pad0 <= T - P < T <= q*T`（且 `r >= 0`），故 `overflow <= -P < 0`，
   **所有 65536 个 slide 都不触发**；`q=1` 时最小余量 `margin = -overflow >= P`
   （`r=0` 时在 `pad0 = T-P` 达到 `P = 16 KiB`），`q>=2` 更大。
   **结论：所有页对齐 slide 安全 ⇔ `G >= T = 32 MiB`。**
2. **`0 <= G < T`（`q = 0`）**：
   `overflow = pad0 - r`；条件 `pad0 <= r`。
   因 `0 <= r < P` 而 `pad0` 是 P 的倍数，只有 **`pad0 = 0`** 通过
   （若 `r > 0`，该安全点余量 `r`；若 `r=0`，余量 0，恰为 `<=` 等号）。
   `pad0 = 0` ⇔ `slide ≡ gPhysBase + 0 (mod T)`（在 `pb0 ≡ 0 mod T` 且
   `gPhysBase` P 对齐时），在 `[0, S)` 中有 `S/T = 32` 个解。
   其余 `65536 - 32 = 65504` 个 slide 触发，正越界为
   `pad0 - r ∈ [P - r, T - P - r]`。
   对 RAPHAEL retry-10 `r=0`：越界范围 `[0x4000, 0x1FFC000]`；**最大越界
   `T - P = 0x1FFC000 = 33,538,048 B`**，最小正越界 `P = 16,384 B`。

### 4.3 为何 `!ARM_LARGE_MEMORY` 分支有 padding，以及 `XNU_MONITOR=0` 的差异

- `!XNU_MONITOR && !ARM_LARGE_MEMORY`（`:1924-1925`）中，`physmap_base =
  phystokv(topOfKernelData)` 把物理 aperture 紧接在内核数据后，后续动态
  分配（`static_memory_end`/`dynamic_memory_begin`）紧接该窗口；`arm_vm_physmap_slide`
  的两条（或更多）block 对齐条目各可能多消耗最多 `T - P`，因此源码直接用
  `PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE`（表项上限乘以单条最大 twig 对齐增量）
  同时抬高 `static_memory_end` 和 `physmap_end`，注释 `// worst possible case for
  block alignment` 就是此意。
- `!XNU_MONITOR && ARM_LARGE_MEMORY`（`:1919-1922`，RAPHAEL 路径）：`physmap`
  aperture 被放在 `VM_MIN_KERNEL_ADDRESS` 以下的独立 L1 槽，`static_memory_end =
  phystokv(topOfKernelData)` 与 `physmap` 窗口不连续，所以**不需要**给
  `static_memory_end` 加 padding；但 `arm_vm_physmap_init`（`:1628-1635`）仍然
  给两条 `arm_vm_physmap_slide` 传入 `ARM64_GRANULE_ALLOW_BLOCK | ALLOW_HINT`，
  同样产生至多 `2 * (T - P)` 的 twig 对齐增量，而 `physmap_end`（`:1922`）却
  未加 padding，hence 缺陷。`PTOV_TABLE_SIZE * T` 是现有分支采用的更宽松上界
  （对当前两条目路径实际只需 `2 * T`，见 §5.1）。
- `XNU_MONITOR=1`（`:1544-1617`, `:1908-1916`）中所有 `arm_vm_physmap_slide`
  调用 `granule=0`（`:1562-1606`），不走 block 对齐分支；且
  `physmap_base = ROUND_TWIG(physmap_base)`。RAPHAEL 不编译该分支，本报告不对
  其是否另有边界问题作结论，仅保证 §5 提案不改变其行为。

### 4.4 retry-10 具体数值与反例

实际 retry-10 布局（`docs/STATUS.md` retry-10 行、`docs/archive/status-2026-12.md`
retry-10 记录及工作区 `调试记录/2026-12-31-m1-direct-chain/evidence.json`）：

| 量 | 值 |
| --- | --- |
| `gPhysBase` | `0x80000000`（`board.toml [boot].dram_base`；`0x80000000 = 64 * T`） |
| `gVirtBase` | `0xfffffe0006000000` |
| `segLOWEST` (= kernel `__TEXT` vmaddr) | `0xfffffe0007004000` |
| `kernel_base` | `0x81004000` |
| `topOfKernelData` | `0x81d5c000` |
| `real_phys_size` | `0xbe000000`（`board.toml [memory].xnu_owned_size`，暂定） |
| `K0` | `0x1004000` (16 MiB + 16 KiB = 16,793,600 B) |
| `T1 = top - gPhysBase` | `0x1d5c000` |
| `G = T1 - K0` | `0xD58000` = 13,991,936 B = 13.34375 MiB = 854 页 |
| `r = R mod P` | `0`（`R` 页对齐） |
| `l1 = ((R+S)>>36)+1` | `1`（`(0xbe000000+0x40000000)>>36 = 0`，`+1`） |
| `pb0` | `0xfffffdf000000000` |
| `pe` 最小/最大 | `0xfffffdf0be000000`（slide=0） / `0xfffffdf0fdffc000`（slide=0x3fffc000） |
| `last_end` 最小/最大 | `0xfffffdf0be000000`（slide=0） / `0xfffffdf0fe000000`（slide=0x3fffc000） |
| 触发 slide 数 / 总数 | **65504 / 65536**（安全仅 32 个 `slide = k*T`，`k=0..31`） |
| 最大越界 | `0x1FFC000` = 33,538,048 B（31.984 MiB） |
| 最小正越界 | `0x4000` = 16,384 B |
| `V - max(last_end)` | `0xF02000000`（约 60.03 GiB，未越入 `VM_MIN_KERNEL_ADDRESS`） |

**具体越界反例**（`slide = 0x4000`，即 slide 最小非零页）：

- `physmap_base = 0xfffffdf000004000`，`physmap_end = 0xfffffdf0be004000`；
- 条目 0：`pa=0x80000000`、`va=0xfffffdf002000000`、`len=0x1004000`
  （`orig_off=0`, `new_off=0x4000`，触发 `ROUND_TWIG` 分支 `+0x1ffc000`）；
- 条目 1：`pa=0x81d5c000`、`va=0xfffffdf003d5c000`、`len=0xbc2a4000`；
- `last_end = 0xfffffdf0c0000000`，`last_end - physmap_end = 0x1FFC000 > 0`；
  第 1637 行断言的 `<=` 为假。

**安全例**（`slide = 0` 或 `0x2000000`）：`last_va_end == physmap_end`，余量 0，
仅满足等号；RELEASE 构建 `mach_assert` 关闭时不 panic，但若 `r>0` 才会多出
`r` 字节余量；`slide = 0x2000000` 同样等号。

**边界行为对 `real_phys_size` 的依赖**：对固定 retry-10 几何，只要
`topOfKernelData <= gPhysBase + mem_size` 合法，公式 `overflow = pad0 - qT - r`
不显式含 `R`；`l1` 只在 `R+S` 跨 64 GiB 时阶梯式跳变，而 `pb0` 随之下移 64 GiB
仍模 `T` 为 0，因此 `pad0` 与触发集合不变。模型测试对 `R` 边界集合（`0`、页
±页、`TWIG ±`、`xnu_owned_size ±`、2 GiB/4 GiB 附近、64 GiB L1 跨槽边界，
以及非页对齐 `R`）做了闭式/参考双实现核对（闭式与逐循环参考在全部测试点一致），
并在 retry-10 几何对全部 65536 个 slide 做了全量枚举。

**对越界是否撞入内核 VA 的界**：`pb0` 为 `T` 整数倍、`V` 为 `T` 整数倍，令
`l1 = (R+S)>>36 + 1`，有 `l1*L1 - (R-r) = L1 + S - ((R+S) mod L1) + r`；
由于 `r <= P-1` 且 `slide <= S-P`，在 `gPhysBase` 按 `T` 对齐的 RAPHAEL 情况下
`slide + pad0 <= S`，故
`last_end - V = (slide+pad0) - qT - (l1*L1 - (R-r)) <= S - (L1+S-rem+r) < 0`
（对任意合法 `R`，`rem < L1` 给出 `l1*L1 - R + r > S`），`last_end` 始终严格
小于 `VM_MIN_KERNEL_ADDRESS`；retry-10 全量枚举最大为
`0xfffffdf0fe000000 = V - 0xF02000000`。因此当前 RAPHAEL 的后果是
`physmap_end` 窗口契约/断言被破坏、`physmap`/`PTOV` 覆盖到申报范围之外的
预留 L1 槽，而不是跨入 kernel/low-global VA 槽；`physmap_end` 仍被
`copyio.c:212-213`、`pmap.c:1586,4142`、`lowmem_vectors.c:133-138`
（`lowGlo.lgPhysMapEnd`）、`osfmk/kdp/sk_core.c:393,420` 及 KASAN
（`san/memory/kasan-arm64.c:74-75,385`，RAPHAEL KASAN=0）使用，故属于真实
边界不一致缺陷。

---

## 5. 最小修复提案（仅文本，未落盘；必须同时改 `physmap_l1_entries`）

### 5.1 一致性分析（为什么不能只加 `physmap_end` padding）

- `physmap_l1_entries` 决定 `physmap_base = VM_MIN_KERNEL_ADDRESS -
  (physmap_l1_entries << ARM_TT_L1_SHIFT)` 预留的 L1 槽数量；当前公式
  `((R + S) >> 36) + 1` 保证
  `l1_entries * L1 > R + S`，因而在 `slide <= S - P` 时
  `physmap_base + R < VM_MIN_KERNEL_ADDRESS - P`。
- 若只在 `!XNU_MONITOR && ARM_LARGE_MEMORY` 分支把 `physmap_end` 改为
  `physmap_base + R + pad`（`pad = PTOV_TABLE_SIZE * T = 0x10000000`），
  而不在同一 `ARM_LARGE_MEMORY` 计算 `physmap_l1_entries` 时加上 `pad`：
  - 当 `(R+S) mod L1 >= L1 - pad`（例如 `R+S` 落在每 64 GiB 槽末尾 256 MiB
    带内）时，原 `l1_entries` 只预留到旧 `R+S`; 新 `physmap_end = physmap_base+
    R+pad` 会越过 `VM_MIN_KERNEL_ADDRESS`（最多超出约 `pad - 2P`），进入
    `VM_MIN_KERNEL_ADDRESS` 起的内核/low-global L1 槽；而
    `init_ptpages(cpu_tte, physmap_base, ROUND_L1(physmap_end), ...)`
    （`:2017`）的 `ROUND_L1` 会跨槽并要求多一个 L1 槽，和 `:2009`
    已建立的 kernel L1 表发生语义冲突/额外 L2 表分配，并且
    `physmap_base` 本身预留的 VA 空间不足。
  - 反之，把同一 `pad` 同时加入 `physmap_l1_entries` 的分子后，
    `l1_entries * L1 > R + pad + S`，于是 `physmap_base + R + pad < V - P`
    恒成立，`ROUND_L1(physmap_end) <= VM_MIN_KERNEL_ADDRESS`，不会碰
    kernel 的 L1 槽；只有在 `(R+S) mod L1 >= L1 - pad` 时 `l1_entries`
    才从 `k+1` 增为 `k+2`（`physmap_base` 下移 64 GiB），这正是保持
    `physmap` 保留区间足够所必需的。
- `ARM_LARGE_MEMORY && !XNU_MONITOR` 的 `static_memory_end =
  phystokv(topOfKernelData)`（`:1921`）与 `physmap` 窗口不连续，加 `pad`
  到 `physmap_end` 后**不需要**改 `static_memory_end`；这与 `!ARM_LARGE_MEMORY`
  分支不同（那里动态区紧跟在 `physmap_end` 后，所以 `:1924-1925` 两行都加）。
- 对当前 retry-10 `R=0xbe000000`，`R + pad + S = 0x10e000000`（4.21875 GiB）
  仍 `< 64 GiB`，因此 `physmap_l1_entries` 实际仍为 `1`，`physmap_base` 不变；
  但对 64 GiB 槽末尾附近的 `R`，`physmap_l1_entries` 的同步项会实际多留一个
  64 GiB 槽，不能省略。
- `pad` 取值：`!XNU_MONITOR` 分支 `arm_vm_physmap_init` 实际只有 2 个条目，
  每条至多加 `T - P`，故 `2 * T` 已是精确上界；采用
  `PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE`（`8 * T = 0x10000000`）与
  `:1924-1925` 既有“worst possible case for block alignment”语义和最大表项数
  上界一致，且不依赖当前条目数不变。若后续减少保守度可改为
  `2 * ARM_TT_TWIG_SIZE`，但需与 `arm_vm_physmap_init` 条目数同步。

### 5.2 建议 diff 草案（仅报告文本，不生成补丁文件）

对 `osfmk/arm64/arm_vm_init.c`（pin `d4514f0b...` 行号 1895-1927）：

```diff
@@ -1893,8 +1893,15 @@
 #endif
 
 #if defined(ARM_LARGE_MEMORY)
-	unsigned long physmap_l1_entries = ((real_phys_size + ARM64_PHYSMAP_SLIDE_RANGE) >> ARM_TT_L1_SHIFT) + 1;
+#if !XNU_MONITOR
+	/* !XNU_MONITOR block-aligned PTOV entries can consume up to
+	 * PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE of twig alignment padding;
+	 * reserve the same VA range in the L1 backing below VM_MIN. */
+	unsigned long physmap_align_pad = (PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE);
+#else
+	unsigned long physmap_align_pad = 0;
+#endif
+	unsigned long physmap_l1_entries = ((real_phys_size + physmap_align_pad + ARM64_PHYSMAP_SLIDE_RANGE) >> ARM_TT_L1_SHIFT) + 1;
 	physmap_base = VM_MIN_KERNEL_ADDRESS - (physmap_l1_entries << ARM_TT_L1_SHIFT);
 #else
 	physmap_base = phystokv(args->topOfKernelData);
@@ -1918,10 +1925,10 @@
 #else
 #if defined(ARM_LARGE_MEMORY)
 	/* For large memory systems with no PPL such as virtual machines */
 	static_memory_end = phystokv(args->topOfKernelData);
-	physmap_end = physmap_base + real_phys_size;
+	physmap_end = physmap_base + real_phys_size + physmap_align_pad; // worst possible case for block alignment
 #else
 	static_memory_end = physmap_base + mem_size + (PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE); // worst possible case for block alignment
 	physmap_end = physmap_base + real_phys_size + (PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE);
 #endif // ARM_LARGE_MEMORY
 #endif
```

说明：`#if !XNU_MONITOR` 分支内 `physmap_align_pad` 声明在函数块作用域，
在 `:1925` 的 `!XNU_MONITOR && ARM_LARGE_MEMORY` 分支可见；`XNU_MONITOR=1`
时 `physmap_align_pad=0`，不改变其现有 `physmap_l1_entries`/`physmap_end`
行为。提案不改 `board.toml`、不改 ADT/boot 链，也不改 `!XNU_MONITOR &&
!ARM_LARGE_MEMORY` 的既有 padding。

---

## 6. 与 `T-M1-16` retry-10 的关系

- 本任务（`T-M1-PRE-02`）只做主机证明/证伪并新增本报告与
  `tests/test_physmap_padding_model.py`，**零修改** XNU 补丁、配置、
  `board.toml`、boot/device 或任何既有文件；retry-10 镜像
  （sha256 `24e3350441663628e4c95abe52c46bae577e7358c9effcc820b2dbbae70934a1`）
  不因本任务改变，仍按原停止条件单次 RAM-only 验证。
- 对 retry-10 当前 RELEASE 内核：`pins/xnu.toml [config] kernel_config =
  RELEASE`、`MACH_ASSERT=0`，`arm_vm_init.c:1637` 的 `assert()` 按
  `osfmk/kern/assert.h:155` 编译为空操作，故预计**不会**在该行直接 panic；
  但按 §4 公式 99.951% 的 slide 上 `temp_ptov_table` 末条目映射越过
  `physmap_end`，`physmap_end` 对外申报范围短于实际 `ptov_table` 映射范围
  （`copyio`/`pmap`/`lowGlo` 等边界判定不一致）；若未来切
  DEVELOPMENT/DEBUG（含 `mach_assert`），则会在 `arm_vm_physmap_init`
  的 assert 处 panic（此时尚未到 bringup/`bsd_init`，屏上仅到 `arm_init`
  蓝标阶段）。
- 建议主控在 retry-10 单变量 RAM 结果之后，按 `docs/PRE-MORTEM.md` B1 和
  AGENTS 工作流**单独立卡**，在 `xnu-tree` 分支更新 `core/0001`（或新补丁，
  以实际树状态为准）合入 §5 的 `physmap_align_pad` + `physmap_l1_entries`
  同步修复，跑 `tools/xnu-tree verify` + macOS kernel CI，再按 M1 门槛验证；
  不把该内核改动混入 retry-10 单变量镜像，也不在本次任务直接写补丁文件。

---

## 7. 主机验证与证据

- `python3 -m unittest -v tests.test_physmap_padding_model`：13 个测试全部通过
  （约 2.1 s）：
  - 常量/对齐/自洽检查（`PAGE_SIZE=0x4000`、`PAGE_MASK`、32 MiB twig、
    64 GiB L1、slide mask/alignment、`XNU_MONITOR=0`、`ARM_LARGE_MEMORY=1`）；
  - 闭式 vs 逐条目源码参考实现在 `real_phys_size` 边界集合 × slide 代表点 ×
    两套几何（退化零窗口 + retry-10 几何）上全等（>400 组），并核对
    overflow 解析公式；
  - retry-10 `real_phys_size=0xbe000000` 全量 65536 个页对齐 slide 双实现
    逐项相等 + 计数断言（65504 触发 / 32 安全 / max 0x1FFC000 / min positive
    0x4000 / max last_end 0xfffffdf0fe000000）；
  - 具体反例（`slide=0x4000`）与安全等号例（`slide=0`）数值；
  - 通用 `G` 阈值 `G<T` 与 `G>=T`（全 slide 扫描）；
  - 非页对齐 `real_phys_size` 的 round-down `r` 行为；
  - 4 个建模变异负例均被 `assertNotEqual`/`assertRaises` 检出：
    (a) 在 `ARM_LARGE_MEMORY` 分支错误增加
    `PTOV_TABLE_SIZE * ARM_TT_TWIG_SIZE` padding；
    (b) 漏掉 `physmap_l1_entries` 的 `+1`；
    (c) 去掉 `slide` 的 `& ~PAGE_MASK` 掩码；
    (d) 跳过 `arm_vm_physmap_slide` 的 twig 对齐分支；
  - L1 跨 64 GiB 槽边界（`R+S` 阈值前后）的 `physmap_l1_entries` 双实现核对。
- 证据归档（工作区仓库外）：
  `调试记录/2026-12-31-physmap-alignment-analysis/`（`README.md`、`结论.md`、
  脱敏 `commands.txt`、`logs/` 含 unittest 输出与关键源码行号摘录）。
- 未做/限制：未改 XNU 补丁/配置/`board.toml`，未重编内核 CI，未运行
  `tools/xnu-tree sync/verify/export`，未接触手机/未执行 fastboot 或写入；
  `real_phys_size` 仍为 `board.toml` 暂定值 `0xbe000000`，真机 bootloader
  实际 `memSize/topOfKernelData` 仍待 M1 RAM 启动取证后以 §4 公式复算。
