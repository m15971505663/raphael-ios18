# T-M1-PRE-10 — 早期页表空闲池 `tt_entry_free` 几何、`VM_PAGE_WAIT` 与可抢占性根因取证

- **任务**：`T-M1-PRE-10`（纯主机只读源码/二进制/配置取证 + 模型测试；不改任何既有补丁/配置/代码，不触机）
- **pinned XNU**：commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`（`xnu-11215.81.4`，与 `pins/xnu.toml [xnu].commit` 一致）。文中 `osfmk/...`、`pexpert/...`、`makedefs/...` 行号如无特别说明均指该 pin 的原始文件；已应用 `main` 补丁后的偏移另行标注。
- **只读取证方式**：上游文件通过 `git --git-dir=<XNU_BARE> show <pin>:<path>` 读取；本仓文件路径均为 `<REPO>` 相对路径；真机映像观测事实直接采用 `T-M1-57`（exp24-pvtrace）已归档的 L5 读数（`code=9`、`val8=30`），本卡不接触设备、队列或其它 worktree。
- **观测分支参考（只读 git 对象）**：`feat/overnight-m1-guard` 提交 `9ef9520` 的 `core/0007` 插桩（`raphael_arm_init_bar_impl` / `raphael_post_step`）与 `e86a77c`/`0a9b64a`（exp22/23）。观测插桩不属于 `main`，本报告仅用于还原 exp24 的 `virtual_space_start` 预算，并明确区分 `main` 正式路径。
- **模型测试**：`tests/test_pmap_early_tt_model.py`（纯标准库 `unittest`，含仓内契约断言与 3 个临时副本变异负例）。

---

## 0. 结论摘要（判决先行）

1. **页表空闲池在 RAPHAEL 16 KiB 配置下初始容量为 0，且不存在“预填页表页池”。** `kernel_pmap->tt_entry_free` 位于 BSS 的 `kernel_pmap_store`，初值 NULL；全局 `free_page_size_tt_list`/`free_tt_list` 在 `pmap_bootstrap()` 被显式清空（`osfmk/arm/pmap/pmap.c:2349-2354`），且只服务于用户 pmap 根表的 `pmap_tt1_allocate()`，与内核页表 `pmap_tt_allocate()` 无关。RAPHAEL 的 `PAGE_SIZE=16 KiB`、`native_pt_attr=pmap_pt_attr_16k`（`pt_attr_page_size=16 KiB`、`pt_attr_leaf_level=3`），`pmap_tt_allocate()` 内 `if (PAGE_SIZE > pmap_page_size)` 的拆分分支（pin `pmap.c:3675-3696`）恒假，所以一个 16 KiB 页表页只提供 **1 个** `tt_entry`，不会产生额外子表；`pmap_tt_deallocate()` 的归还分支在启动早期也尚未发生。`pmap_data_bootstrap()` 只从物理 `avail_start` 预留 PTD 描述符等结构，不向 `tt_entry_free` 放入任何页表页。因此第一次遇到缺 L3 页表的 `pmap_expand()` 必然进入 `pmap_pages_alloc_zeroed()` 慢路径。
2. **`map_addr` 是在第 122 次迭代跨出静态预建的 128 MiB 动态 L3 覆盖区，而不是遇到 L2 block 描述符。** `pmap_bootstrap(vstart)` 的 `vstart = ROUND_TWIG(dynamic_memory_begin)`（pin `arm_vm_init.c:2255,2283；pmap.c:2356`），本机布局为 `0xFFFFFE0008000000`。`arm_vm_init` 的 L3 预建循环按 `mem_segments=(mem_size+0x0FFFFFFF)>>28=12` 得 `va_l1_end = vstart + 122 MiB`（`Video=0`，2 MiB 对齐后仍为 122 MiB），但循环按 32 MiB L2 twig 分配整张 L3 页（pin `arm_vm_init.c:2293-2333`），实际最后一张 L3 表覆盖完整 twig，故可用覆盖区间为 `[vstart, vstart+128 MiB) = [0xFFFFFE0008000000, 0xFFFFFE0010000000)`。exp24 观测分支的 `ml_io_map`/`ml_map_cpu_pio`/`pmap_steal_memory` 到 `pmap_startup` 入口合计消耗 `0x7E1C000 = 126.109375 MiB`，`virtual_space_start=0xFFFFFE000FE1C000`，距覆盖末端仅 `0x1E4000 = 121` 页；第 122 次 `pmap_enter` 的 `map_addr=0xFFFFFE0010000000` 首次越界，`pmap_pte→pmap_tt3e→pmap_ttne(L3)` 因 L1/L2 表存在但 L2 项为 `ARM_TTE_EMPTY`（`!= TABLE|VALID`，pin `pmap_pt_geometry.h:550-566`）返回 `PT_ENTRY_NULL`，触发 `pmap_expand`→`pmap_tt_allocate`。该处 L2 项是空项而非 block 描述符（physmap block 在独立 L1 槽 `0x7DF`，不在动态槽 `0x7E0`）；RELEASE 下 `pmap_ttne` 的 block 分支也不会 panic，同样返回 NULL。`val8=(122>>2)=30`，与 exp24 L5 读数（`code=9`、`val8=30`）完全一致。**若去掉 guard 色带/探针额外 `ml_io_map`（正式 `main` 只有原生 `ml_io_map` 调用），`virtual_space_start` 在 `pmap_startup` 入口仅 `0x30FC000 = 48.984375 MiB`，`vm_pages` 偷内存最多 576 页（9 MiB）结束于约 58 MiB，距 128 MiB 覆盖末端仍有约 70 MiB 余量，不会在第 ~120 页触发（首次越界需 >5000 次迭代）。**
3. **`pmap_is_preemptible()` 在 `pmap_tt_allocate` 调用时刻为 TRUE（由 `startup_phase < STARTUP_SUB_EARLY_BOOT` 项决定），死锁是 `vm_page_grab()` 内的热自旋，不是 `thread_block` 死等。** 路径上 `thread->machine.preemption_count` 由 `arm_init()` 置 0（pin `arm_init.c:479`），`arm_vm_init()` 的 `disable_preemption():2285`/`enable_preemption():2409` 成对，`pmap_lock_preempt`/`pmap_unlock`（`pmap_internal.h:290-327,401-415`）也成对恢复；但 `start.s:495` 屏蔽 DAIF 后直到 early-boot 阶段前未开中断，`preemption_enabled()` 还要求 `ml_get_interrupts_enabled()`（`sched_prim.c:7495-7499`），故第一项为 FALSE；`vm_page_bootstrap()` 在 `vm_resident.c:1087` 调用 `kernel_startup_initialize_upto(STARTUP_SUB_PMAP_STEAL)` 把 `startup_phase` 置为 `STARTUP_SUB_PMAP_STEAL=5`（`startup.h:59-79`），而 `STARTUP_SUB_EARLY_BOOT=17`，故第二项为 TRUE，`pmap_is_preemptible()` 真值 **TRUE**（pin `pmap_data.h:1778-1780`）。因此 `pmap_pages_alloc_zeroed()`（pin `pmap_data.c:1276,1314-1339`）不返回 `KERN_RESOURCE_SHORTAGE`，而是设置 `TH_OPT_VMPRIV` 后进入 `while ((mem=vm_page_grab())==NULL) ...`。此时 `vm_page_free_count=0`（BSS 初值，只有 `pmap_startup()` 在本次偷页返回后的释放循环 `vm_resident.c:1586/1594` 才 `vm_page_release_startup()` 增加），`vm_page_free_target=0`（`vm_resident.c:489` 初值，直到后续 `vm_pageout.c:3869-3877` 才设置）。`vm_page_grab()` 在 `vm_resident.c:3357` 进入 `while (vm_page_free_count == 0)` 并调 `VM_PAGE_WAIT()`（`vm_page_internal.h:543` → `vm_page_wait` pin `vm_resident.c:3992`）：`is_privileged=true` 但 `free_count==0`，随后 `if (vm_page_free_count >= vm_page_free_target)` 即 `0 >= 0` 为真，在 pin `vm_resident.c:4014-4016` **立即返回 TRUE**，永远不会走到 `assert_wait/thread_block`（`vm_resident.c:4088,4106`）。于是 `vm_page_grab` 的 `while` 循环不断解锁/加锁热自旋；`pmap_pages_alloc_zeroed` 不返回，`pmap_tt_allocate` 不会执行到后面的 `code=10`（`ptd_alloc` 循环前），更不会到 `code=11` 或外层重试 `code=5/6`。这精确解释“屏幕最后停在 `code=9` 且不再变化”。
4. **正式根因与建议修复**：根因是 XNU 的“pre-VM 早期映射必须全部落在 `arm_vm_init` 已静态预建 L3 的 128 MiB 窗口内”这一隐式契约被破坏：观测分支 8 次重复 `ml_io_map` 同一 framebuffer（7 个 `use_io_map=1` 色带 + `post_step` 首次映射，共 `8×0x9A4000=77.125 MiB`）叠加原生 `bringup`（44.953 MiB）、`ml_map_cpu_pio`（2.625 MiB）、GIC/timer（48 KiB）与 VM 启动偷页（1.359 MiB）达 126.109 MiB，跨出 128 MiB 窗口后进入无法在 VM 页释放前工作的 `pmap_tt_allocate` 慢路径。正式 `main` 无 guard 色带时预算仅 48.984 MiB（含 `vm_pages` 9 MiB 也仅约 58 MiB），**在 `pmap_startup` 阶段不会触发该死锁**。为消除结构性死锁而非做症状补偿，推荐 **方案 B：在 `osfmk/arm64/arm_vm_init.c` 动态区 L3 预建循环的 `va_l1_end` 预算中显式增加早期预留（最小改动为 `+ ARM_TT_L2_SIZE` 即 32 MiB，使实际覆盖从 128 MiB 增至 160 MiB）**；该改动只影响 `arm_vm_init` 后段新追加一张 16 KiB L3 页，不改变既有映射，无 `board.toml` 物理值依赖。观测分支下一轮单变量 L5 只加这一项即可验证 `code=12/13/14/15/16` 出现。备选（仅修观测分支膨胀）：在 guard `core/0007` 中缓存一次 framebuffer `ml_io_map` 返回 VA 复用（`post_step` 已有 `ps_fb` 缓存模式），不触碰 `main`。详见 §4。

---

## 1. Q1：页表空闲池容量、来源与消耗路径

### 1.1 RAPHAEL 实际页表几何（宏与取值证据）

| 符号 / 属性 | 取值 | 来源（pin 行号 / 本仓文件） |
| --- | --- | --- |
| `__ARM_16K_PG__` | `1` | `core/0001` 新增 `pexpert/pexpert/arm64/RAPHAEL.h`（`#define __ARM_16K_PG__ 1`）；`board_config.h` RAPHAEL 分支 `#include <pexpert/arm64/RAPHAEL.h>` |
| `__ARM64_PMAP_SUBPAGE_L1__` | 未定义 | `RAPHAEL.h` `#undef __ARM64_PMAP_SUBPAGE_L1__` |
| `ARM_PGSHIFT` / `PAGE_SHIFT` | `14` / `14` | pin `osfmk/arm64/proc_reg.h:1232-1246`；pin `osfmk/mach/arm/vm_param.h:67-73`（`KERNEL_PRIVATE && __ARM_16K_PG__`） |
| `PAGE_SIZE` | `0x4000`（16 KiB） | pin `osfmk/mach/arm/vm_param.h:72` |
| `ARM_TT_L1_SIZE` / `SHIFT` / `OFFMASK` | `0x1000000000`（64 GiB）/`36`/`0x0FFFFFFFFF` | pin `osfmk/arm64/proc_reg.h:1282-1284,1380-1384`（16K 分支） |
| `ARM_TT_L2_SIZE` / `SHIFT` | `0x02000000`（32 MiB）/`25` | pin `osfmk/arm64/proc_reg.h:1335-1337,1392-1396`（`ARM_TT_TWIG_SIZE=ARM_TT_L2_SIZE`） |
| `ARM_TT_L3_SIZE` / `SHIFT` | `0x4000`（16 KiB）/`14` | pin `osfmk/arm64/proc_reg.h:1350-1354,1402-1406` |
| `ARM_LARGE_MEMORY` | `1` | pin `makedefs/MakeInc.def:360-369`（`PLATFORM=MacOSX` 时 `-DARM_LARGE_MEMORY=1`，`ARM64_LINK_ADDR=0xfffffe0007004000`）；RAPHAEL 配置与链接地址沿用 MacOSX 布局 |
| `XNU_MONITOR` | 未定义（取 0） | `board_config.h` 仅 Apple SoC 分支定义；RAPHAEL 块与 `RAPHAEL.h` 均不定义 |
| `ARM_PARAMETERIZED_PMAP` | 未定义（取 0） | 仅 H*.h/VMAPPLE.h 定义；`RAPHAEL.h` 不定义；`pmap_get_pt_attr(pmap)` 走 pin `pmap_pt_geometry.h:160-166` 的 `native_pt_attr` 分支 |
| `native_pt_attr` | `&pmap_pt_attr_16k` | pin `pmap.c:293-317`（`#if __ARM_16K_PG__`） |
| `pta_root_level` / `pta_max_level` / 叶级 | `1` / `3` / `3` | pin `pmap.c:297`；`pmap.c:293-311`；`pt_attr_leaf_level` pin `pmap_pt_geometry.h:474-478`（twig=`max-1=2`，leaf=3） |
| `pt_attr_page_size(pmap)` | `16384`（16 KiB） | pin `pmap.c:308`；getter pin `pmap_pt_geometry.h:209-213` |
| 每页表页 `tt_entry`（8 字节）数 | `2048` | `0x4000 / 8 = 2048`；一个 L3 表覆盖 `2048×0x4000 = 32 MiB` |
| `PAGE_SIZE > pt_attr_page_size` | 假（`0x4000 > 0x4000` 为 0） | pin `pmap.c:3675-3676`，拆分余页到 `pmap->tt_entry_free` 的循环（`3675-3696`）不执行 |

### 1.2 各空闲池初始化位置与预填数量

- **`pmap->tt_entry_free`（内核页表 `pmap_tt_allocate` 首先弹出，pin `pmap.c:3622-3630`）**：
  - `kernel_pmap` 来自静态 `struct pmap kernel_pmap_store`（pin `pmap.c:420-421`），位于 BSS；`pmap_bootstrap()` 初始化 `kernel_pmap->tte = cpu_tte` 等字段（pin `pmap.c:2247` 附近），**不写 `tt_entry_free`**，故初始为 NULL/0。
  - 用户 pmap 路径 `pmap_create()` 显式 `p->tt_entry_free = (tt_entry_t *)0`（pin `pmap.c:3072`），随后用 `pmap_tt1_allocate` 分配根表。
  - 填充 `pmap->tt_entry_free` 只有两处：(a) `pmap_tt_allocate()` 本地慢路径在 `PAGE_SIZE > pmap_page_size` 时把一个物理页剩余子页挂入（pin `pmap.c:3691-3694`，RAPHAEL 不触发）；(b) `pmap_tt_deallocate()` 在表 refcount 归零且窗口未满整页时挂入（pin `pmap.c:3742-3780`），或释放整页（pin `pmap.c:3784-3795`）。启动早期无任何 `pmap_tt_deallocate()` 调用，因此 **`pmap->tt_entry_free` 在 `pmap_startup` 阶段恒为 NULL，预填页数 = 0**。
  - 特别地，RAPHAEL 16 KiB 配置 `max_pt_index = PAGE_SIZE / pt_attr_page_size = 1`（pin `pmap.c:3721`）；`pmap_tt_deallocate` 的整页释放分支（`pt_free_entry_cnt==1==max_pt_index`，pin `pmap.c:3755-3772`）在 refcnt 为 0 时直接 `pmap_pages_free`，也不会把 16 KiB 页拆成多个子表缓存。
- **全局 `free_page_size_tt_list`/`free_page_size_tt_count`/`free_tt_list`/`free_tt_count`**：
  - 在 `pmap_bootstrap()` 末尾显式清零：pin `pmap.c:2349-2354`。
  - 消耗：`pmap_tt1_allocate()`（pin `pmap.c:3467-3546`）在 `size==PAGE_SIZE` 且 `free_page_size_tt_count!=0` 或 `size<PAGE_SIZE` 且 `free_tt_count!=0` 时弹出（pin `pmap.c:3493-3502`）；它只服务 pmap 根表分配（`pmap_create` 路径），**`pmap_tt_allocate()` 完全不查询这两个全局表**。归还/补充：`pmap_tt1_allocate` 的 `size<PAGE_SIZE` 拆分余页（pin `pmap.c:3520-3536`）与 `pmap_tt1_deallocate`（pin `pmap.c:3548-3605`，挂入 `free_tt_list`/`free_page_size_tt_list` 见 `3565-3581`）。RAPHAEL 16 KiB 根表 `pmap_root_alloc_size` 恰为整页，且启动早期无 pmap 创建/销毁，初始亦为空。
- **`pmap_data_bootstrap()` 与 `init_ptpages()`**：
  - `pmap_data_bootstrap()`（pin `pmap_data.c:571-700`）从物理 `avail_start` 划出 `pp_attr_table`、`pv_head_table`、`ptd_root_table`（`num_leaf_page_tables = mem_size/((PAGE_SIZE/8)*ARM_PGBYTES)=0xbe000000/(2048*16384)=95`，pin `pmap_data.c:618-639`）以及 PTD 描述符页，供 `ptd_alloc()` 使用；它**不分配页表页本身、不写入 `tt_entry_free`**。
  - `init_ptpages()`（pin `arm_vm_init.c:1819-1842`）只分配并安装 **L1→L2 表页**（`*l1_tte = ... TABLE | VALID | attrs`），不建立 L3；`arm_vm_init` 的 L3 预建循环（pin `arm_vm_init.c:2319-2325`）通过 `alloc_ptpage(FALSE)` 直接分配 L3 页并用 `pmap_init_pte_page(kernel_pmap, ptp, va_l2, 3, TRUE)` 绑定 PTD，这些页直接挂到页表树中，**不会进入任何 `tt_entry_free` 空闲池**。
- **结论**：不存在“预填了多少页表页”的正数；内核在此时没有任何可弹出的 `tt_entry` 子表（pool count = 0），首次缺 L3 页表必然走 `pmap_tt_allocate` 的慢路径（pin `pmap.c:3634`），随后立即卡在页物理分配（§3）。

### 1.3 为何在 `vm_pages` 第 ~122 次映射才进入慢路径

不是因为 `tt_entry_free` 被消耗完（它从头到尾为空），而是因为 **前 121 次映射地址都落在 `arm_vm_init` 已建好 L3 页表指针的 128 MiB 动态窗口内**，`pmap_pte(pmap,v)` 返回的是某个 L3 页内 PTE 槽地址（即使 PTE 内容为空，地址也非 NULL），`pmap_enter_options_internal` 的 `while ((pte_p = pmap_pte(...)) == PT_ENTRY_NULL)`（pin `pmap.c:6202-6215`）不进入；第 122 次的 `map_addr` 跨过最后一张 L3 表覆盖末端（32 MiB 整 twig 边界），对应的 L2 项为 `ARM_TTE_EMPTY`，`pmap_ttne(...,3,v)` 返回 NULL，才首次调用 `pmap_expand`→`pmap_tt_allocate`。详细几何见 §2。

---

## 2. Q2：`virtual_space_start` 与 `map_addr` 几何

### 2.1 `arm_vm_init` 的 `init_ptpages` 三次调用与参数语义

`init_ptpages(tt,start,end,static_map,table_attrs)`（pin `arm_vm_init.c:1805-1842`）：对 `[start,end)` 内每个 L1 槽，若 `*l1_tte == ARM_TTE_EMPTY` 则 `alloc_ptpage(static_map)` 分配一个 **16 KiB L2 表页**、清零并写 L1 项为 `TABLE|VALID|table_attrs`；**它只建 L2 表，不建 L3 表**。`static_map` 只决定 `alloc_ptpage()` 从只读页表区还是 `avail_start` 分配；RAPHAEL 未定义 `KERNEL_INTEGRITY_KTRR/CTRR`，pin `arm_vm_init.c:460-462` 强制 `map_static=FALSE`，所以三次传 TRUE/FALSE 在本机都从 `avail_start` 取页。

| 调用点（pin） | 实参区间 | `static_map` / 属性 | 本机实际动作 |
| --- | --- | --- | --- |
| `arm_vm_init.c:2009` | `[gVirtBase, dynamic_memory_begin)` = `[0xFFFFFE0006000000, 0xFFFFFE0007D68000)` | `TRUE`，`AP_USER_NA` | 为 L1 槽 `0x7E0`（内核静态镜像/低全局/静态 physmap 窗口所在槽）分配并清零 1 张 L2 表；**仅 L1→L2**，不建 L3（此时 `static_map` 被 `460-462` 降为 FALSE） |
| `arm_vm_init.c:2017`（`ARM_LARGE_MEMORY`） | `[physmap_base, ROUND_L1(physmap_end))`；本机 `physmap_base` 在槽 `0x7DF` 内、`ROUND_L1(physmap_end)=VM_MIN_KERNEL_ADDRESS`，半开区间只含槽 `0x7DF` | `TRUE`，`XN|AP_USER_NA` | 为独立物理 aperture 槽 `0x7DF` 分配 1 张 L2 表；供稍后 `arm_vm_physmap_init` 用 32 MiB L2 block 映射页表（不建 L3，也不进入 `tt_entry_free`） |
| `arm_vm_init.c:2157`（`ARM_LARGE_MEMORY` 分支） | `[dynamic_memory_begin, ROUND_L1(dynamic_memory_begin))`；`ROUND_L1` 向上取 64 GiB L1 边界，`start<end` 仅覆盖包含 `dynamic_memory_begin` 的槽 `0x7E0` | `FALSE`，`XN|AP_USER_NA` | 该槽已在 `:2009` 有 L2 表，`*l1_tte!=EMPTY` 跳过分配；此处确保任何未覆盖情形下该动态 L1 槽也有 L2 表，**仍不建 L3** |
| `arm_vm_init.c:2163`（`#else`，`!ARM_LARGE_MEMORY`） | `[dynamic_memory_begin, VM_MAX_KERNEL_ADDRESS)` | `TRUE`，`XN|AP_USER_NA` | **RAPHAEL 不编译此分支**（`ARM_LARGE_MEMORY=1`），只作对照：无大内存配置时给全部剩余内核 VA 建 L2 表 |

真正为动态早期区建立 L3 叶子表的是 `arm_vm_init.c:2293-2333` 的 L3 预建循环（见 §2.2）。

### 2.2 `vstart` 取值与 L3 实际覆盖几何

1. `gVirtBase = args->virtBase = 0xFFFFFE0006000000`，`gPhysBase = args->physBase = 0x80000000`，`topOfKernelData = 0x81D68000`（guard exp22–24 打包 layout 记录；与 `boot/device/README.md` retry-10 的 0x81D5C000 同属 32 MiB 块内）。
2. `static_memory_end = phystokv(topOfKernelData)`（pin `arm_vm_init.c:1921`，`!XNU_MONITOR && ARM_LARGE_MEMORY`）：
   `0xFFFFFE0006000000 + (0x81D68000 - 0x80000000) = 0xFFFFFE0007D68000`；`dynamic_memory_begin = static_memory_end`（pin `:1933`）。
3. pin `arm_vm_init.c:2255`：`dynamic_memory_begin = ROUND_TWIG(dynamic_memory_begin)`，32 MiB 对齐后为 **`vstart = 0xFFFFFE0008000000`**；随后 pin `:2283` `pmap_bootstrap(dynamic_memory_begin)`，pin `pmap.c:2356` `virtual_space_start = vstart`。
4. L3 预算（pin `arm_vm_init.c:2293-2298`）：
   - `mem_size = args->memSize = 0xBE000000`（`board.toml [memory].xnu_owned_size`，来源 `spec:docs/ARCHITECTURE.md#A.1`）；
   - `mem_segments = (0xBE000000 + 0x0FFFFFFF) >> 28 = 0xCDFFFFFF >> 28 = 12`；
   - 声明末端 `va_l1_end = vstart + ((2 + 12*10) << 20) + round_page(Video.v_height * Video.v_rowBytes)`。`boot/darwin` 的 `darwin_xnu_zero` 不写 `Video`（`boot/darwin/src/darwin_xnu.c`；`boot/darwin/tests/test_darwin.c` 断言 0），故加数为 0；向上对齐 2 MiB 边界后仍为 `vstart + 122 MiB`。
5. **覆盖末端是 128 MiB 而非 122 MiB**：循环 `va_l2 += ARM_TT_L2_SIZE`（pin `:2327`），内层 `while (va_l2 < va_l2_end)` 在 `va_l2 = vstart+96 MiB < vstart+122 MiB` 时再分配一整张 L3 页（覆盖 `[+96,+128) MiB`），下一次 `va_l2=vstart+128 MiB` 才退出。因此实际可用 L3 指针覆盖：
   `[vstart, vstart + 4×32 MiB) = [0xFFFFFE0008000000, 0xFFFFFE0010000000)`（4 张 L3 页，每张 16 KiB）。
   `va_l1_end` 之后的 `[+122,+128) MiB` 虽然也已有有效 L3 表，这是后文精确对齐“第 122 次”而不是第 ~300 次的原因。

### 2.3 `virtual_space_start` 消耗预算（exp24 观测分支 vs 正式 main）

`io_map()` 在早期 `startup_phase < STARTUP_SUB_KMEM` 分支每次执行 `start = virtual_space_start; virtual_space_start += round_page(size); pmap_map_bd(start, ...)`（pin `osfmk/arm/io_map.c:95-115`）；`pmap_steal_memory_internal()` 每次把 `virtual_space_start` 增加 `size`（按对齐后精确字节，pin `vm_resident.c:1295-1297`），并用 `map_addr=round_page(addr)` 逐 16 KiB 页 `pmap_enter`（pin `:1304-1345`）。由于后者可能不按页对齐增长，`pmap_startup` 开头会 `virtual_space_start = round_page(virtual_space_start)`（pin `vm_resident.c:1427-1429`），本场景所有累计均为 16 KiB 整数倍，无舍入差。

#### (a) guard 观测分支（exp22/23/24）预算表

| 来源 | 调用/大小 | 推进量（字节） | 依据 |
| --- | --- | --- | --- |
| guard 色带 `ml_io_map`（`use_io_map=1`） | `bar_io(5)`、`postvm_b2io(4)`、`b2io(5)`、`bar_io(6)`、`b2io(6)`、`b2io(7)`、`bar_io(7)` 共 7 次，每次 `ml_io_map(0x9c000000,0x9a4000)` | `7×0x9A4000 = 0x437C000` | guard `core/0007` arm_init 段；`io_map.c:106` 按 `round_page(size)` 累加（尺寸已是 16 KiB 倍数） |
| guard `raphael_post_step` 懒映射 | `kernel_bootstrap` 入口 `post_step(1,0)` 首次把静态 `ps_fb` 通过 `ml_io_map(0x9c000000,0x9a4000)` 缓存 | `0x9A4000` | guard `core/0007` 的 `raphael_post_step`；后续 `post_step` 复用 `ps_fb`，不再消耗 |
| bringup `raphael_bringup_init` 9 次 `map_mmio` | FB `0x9a4000` + GCC `0x1f0000` + RSC `0x10000` + CMD_DB `0x20000` + SPMI core `round(0x1100)=0x4000` + SPMI chnls `0x2000000` + SPMI obsrvr `0x100000` + SPMI cnfg `round(0x26000)=0x28000` + WDT `round(0x1000)=0x4000` | `0x2CF4000`（44.953125 MiB） | `drivers/board/raphael/bringup/src/raphael_bringup.c`；常量见 `raphael_early_stage_facts.h:35-41`、`sm8150_clock_rpmh.h:41-53`、`sm8150_clock_rpmh_backend.h:60`、`sm8150_platform_backend.h:59-66`、`sm8150_ram_guard.h:46-47`；`xnu_map_mmio`→`ml_io_map` |
| 原生 GIC/timer `ml_io_map` | `PE_init_platform(TRUE)`→`pe_arm_map_interrupt_controller`：`/arm-io/aic` reg 长 `0x8000`、`/arm-io/aic-timebase` reg 长 `0x1000`→`round=0x4000` | `0xC000`（48 KiB） | pin `pe_identify_machine.c:209,220`；D22AP ADT `/arm-io/aic` `reg=[0x32100000,0x8000,...]`、`aic-timebase reg=[0x32108000,0x1000]` |
| 原生 `ml_map_cpu_pio()` | 6 个模板 CPU 节点（cpu0..5 有 `cpu-impl-reg` `0x10000` + `coresight-reg` `0x40000`，新增 cpu6/7 在 `boot/adt/adtlib.py` 克隆时删除这些属性）→`6×0x50000=0x1E0000`；2 个 cluster（E/P）各有 `acc-impl-reg 0x50000`+`cpm-impl-reg 0x10000`→`2×0x60000=0xC0000` | `0x2A0000`（2.625 MiB） | pin `machine_routines.c:1332-1356`；`boot/adt/adtlib.py` 的 `_apply_cpu_facts` 克隆时 `drop_keys` 含 `cpu-impl-reg/coresight-reg/acc-impl-reg/cpm-impl-reg`；ADT 模板属性实测值见本卡证据摘要 |
| 原生 `pmap_steal_memory`（`startup_phase == PMAP_STEAL`） | `cpu_data_startup_init`: `percpu_section_size(0x4000)×(8-1)=0x1C000`；`vm_page_buckets`: `262144×4=0x100000`；`vm_page_bucket_locks`: `16384×16=0x40000` | `0x15C000`（1.359375 MiB） | pin `osfmk/arm/cpu_common.c:721-747`；pin `vm_resident.c:1099-1168`；`__percpu` 段实测 `0x3258`（舍入 `0x4000`）；`sizeof(vm_page_bucket_t)=4`（`MACH_PAGE_HASH_STATS=0`）；`lck_spin_t` = `struct hslock(uintptr_t 8)+unsigned long(8)=16`（pin `osfmk/arm/locks.h:48-54`、`lock_types.h:107-110`，`LCK_SPIN_IS_TICKET_LOCK=0`）；`ml_get_cpu_count()=topology_info.num_cpus=8` |
| **合计（guard 分支 pmap_startup 入口前）** | | **`0x7E1C000 = 126.109375 MiB`** | `virtual_space_start = 0xFFFFFE0008000000 + 0x7E1C000 = 0xFFFFFE000FE1C000` |

> 未计入的潜在原生 `ml_io_map` 已证实不执行：`serial_init()` 在 D22AP `/defaults` 无 `serial-device` 时早退（`pe_serial.c:867-869`）；`check_for_panic_log()` 因 `/chosen` 无 `embedded-panic-log-size` 属性早退（虽有 `/pram` 节点，`pe_init.c:137-153`）；`sleep_token_buffer_init()` 因无 `stram` 节点早退（`cpu.c:1270-1289`）；`pe_arm_init_debug()` 的 `/arm-io/cpu-debug-interface` 无 `reg` 属性（`hwtrace.c:528-531`）；`pe_init_fiq()` 在 RAPHAEL 下为空（无 `HAS_GIC_V3`）。

**对 exp24 的精确复现**：
- 覆盖末端 `cov_end = 0xFFFFFE0010000000`；`vs = 0xFFFFFE000FE1C000`；`cov_end - vs = 0x1E4000 = 121×0x4000`。
- 第 k 次 `pmap_enter`（`map_addr = vs + (k-1)×0x4000`）首次 `pmap_pte == NULL` 发生在 `k = 122`（`map_addr = cov_end`）。
- guard 在 `pmap_steal_memory_internal` 每次 `pmap_enter` 前已把 `raphael_dbg_iter` 设为 k（初值 1，每轮 `pmap_enter` 成功后 `map_addr += PAGE_SIZE; raphael_dbg_iter++`），`code=9` 的 `val8=(iter>>2)&0xff = (122>>2)=30`，精确匹配 L5 观测 `val8=30`（对应 120..123 区间）；`vm_pages` 总需 `npages*48` 字节（`npages∈[188416,196607]`，大小 8.625–9.0 MiB，554–576 页），总需到约 135.1 MiB，远超 128 MiB，故必然在 122 次处死锁而非完成。
- `pmap_tt_allocate` 内 `code=9` 在其慢路径 `while (pmap_pages_alloc_zeroed(...))` 循环之前；由于 `pmap_pages_alloc_zeroed` 不返回，`code=10`（`ptd_alloc` 循环前）与 `code=11`（分配成功）不可能出现；外层 `pmap_enter_options_addr` 的 `kr` 重试码 5/6 也不出现——与真机屏幕完全一致。

#### (b) 正式 `main`（无 guard 色带/探针）预算与结论

去掉 guard 的 `0x4D20000`（77.125 MiB）后，其余原生项不变（bringup `0x2CF4000` + GIC/timer `0xC000` + `ml_map_cpu_pio` `0x2A0000` + steals `0x15C000`）：
- `virtual_space_start(pmap_startup 入口) = 0xFFFFFE0008000000 + 0x30FC000 = 0xFFFFFE000B0FC000`（偏移 **48.984375 MiB**）。
- `vm_pages` 偷内存需 `npages×48 ∈ [8.625, 9.0] MiB`（552–576 页），映射结束地址约 `0xFFFFFE000B9FC000`（偏移 57.98 MiB），距 `cov_end`（128 MiB）仍有 **70.015625 MiB（约 4481 页）余量**。
- 因此正式 `main` 的 `pmap_startup` 阶段 **不会**在第 ~120 页（或本阶段任何页）跨出预映射区；要跨出需约 `(128-48.98) MiB / 16 KiB ≈ 5060` 次迭代。本次死锁由 guard 观测代码 8 次重复映射同一 framebuffer（77.125 MiB KVA 泄漏）触发，但根因契约仍是 XNU 早期静态 L3 覆盖预算未覆盖/未约束 pre-KMEM 的 `ml_io_map` 总消耗（§4）。

### 2.4 `pmap_pte`/`pmap_expand` 对空项与 block 描述符的行为

- `pmap_pte(pmap, addr)` 定义为 `pmap_tt3e`→`pmap_ttne(pmap, PMAP_TT_L3_LEVEL=3, addr)`（pin `pmap_pt_geometry.h:612-615,640-643`）。
- `pmap_ttne`（pin `:532-568`）从 root L1 逐级查：对每个非目标层，要求 `(tte & (TYPE|VALID)) == (TABLE|VALID)`，否则返回 `TT_ENTRY_NULL`（`:565-566`）；若在 `MACH_ASSERT` 构建遇到 `BLOCK|VALID` 先在 `:559-563` panic。RAPHAEL `RELEASE` 无 `MACH_ASSERT`，所以 **L2 block 描述符和空项都返回 NULL**。本机动态区槽 `0x7E0` 的 L2 项在 128 MiB 处是 `ARM_TTE_EMPTY`（`arm_vm_init` 的 L3 循环未走到 `va_l2` 第 5 个 32 MiB twig），不是 block；block 描述符只出现在独立 physmap L1 槽 `0x7DF` 的 L2 表（由 `arm_vm_physmap_init` 建立 32 MiB block，见 `core/0007` 与 `docs/physmap-alignment-analysis.md`），与本路径无关。
- `pmap_enter_options_internal` 在 `while ((pte_p=pmap_pte(...))==PT_ENTRY_NULL)` 中解锁后调用 `pmap_expand(pmap,v,options,leaf_level=3)`（pin `pmap.c:6202-6207`）。
- `pmap_expand`（pin `pmap.c:7025-7095`）从 root level(1) 到 level 3 逐级：
  - `ttlevel=1`：`pmap_ttne(pmap,2,v)` 返回 L2 表项地址（非 NULL，因为 L1 槽有 L2 表；`pmap_ttne` 在目标层 break 不检查该表项类型）。
  - `ttlevel=2`：`pmap_ttne(pmap,3,v)` 见 L2 项 `EMPTY` → NULL，于是 `while ((ret=pmap_tt_allocate(pmap,&tt_p,3,0)) != KERN_SUCCESS)`（pin `:7052-7066`）。
  - **`pmap_expand` 除 `pmap_tt_allocate` 外没有专门 block split 分支**：在 RELEASE 下若 L2 项为 block，同样因 `pmap_ttne` 返回 NULL 走到 `pmap_tt_allocate`，之后 `pa=kvtophys_nofail(tt_p); tte_p=pmap_ttne(pmap,ttlevel,v); *tte_p = ... TABLE ...`（`:7075-7077`）只会覆盖该 L2 项，不保留原 block 映射（在 `MACH_ASSERT` 构建更早在 `pmap_ttne` 的 block panic 处终止）；因此这条潜在 block 路径是另一个独立隐患，但本卡死锁是 `EMPTY` 路径，先卡在 `pmap_tt_allocate` 的物理页分配。
- `pmap_tt_allocate` 在 `*ttp==NULL` 慢路径里先调用 `pmap_pages_alloc_zeroed(&pa, PAGE_SIZE, alloc_flags=0)`（`options=0` 时 `alloc_flags=0`，不带 `PMAP_PAGES_ALLOCATE_NOWAIT`；pin `pmap.c:3637-3647`）。RAPHAEL `pmap->tt_entry_free==NULL` 且无法从拆分产生条目（§1），于是立即进入慢路径并在该 `while` 的第一次 `pmap_pages_alloc_zeroed` 内永久阻塞。

---

## 3. Q3：`VM_PAGE_WAIT` 与 `pmap_is_preemptible()` 真值

### 3.1 从 `arm_init` 到 `pmap_startup` 的抢占/阶段状态

| 位置（pin） | 动作 / 值 | 对 `pmap_is_preemptible()` 的影响 |
| --- | --- | --- |
| `osfmk/arm64/start.s:495`（及 `:131`） | `msr DAIFSet, #(DAIFSC_ALL)` 屏蔽全部异步中断；后续到 `STARTUP_SUB_EARLY_BOOT` 前无 `DAIFClr` 解锁路径（`machine_routines.c:384` 只在 idle 的 `machine_idle`，不在启动主干） | `ml_get_interrupts_enabled()`（pin `machine_routines.c:421-430`）在启动主干为 FALSE |
| `osfmk/arm/arm_init.c:479`（patch 后 504） | `thread->machine.preemption_count = 0;`（boot thread 由 `thread_bootstrap()` 创建并 `machine_set_current_thread`） | `get_preemption_level()==0` |
| `osfmk/arm/arm_init.c:580`（patch 后 617） | `kernel_startup_initialize_upto(STARTUP_SUB_KPRINTF)`；此前 `arm_init.c:485` 的 `kernel_startup_bootstrap()` 已 `upto(STARTUP_SUB_LOCKS)`（`startup.c:262-285`） | `startup_phase` 由 LOCKS(3) → KPRINTF(4) |
| `osfmk/arm64/arm_vm_init.c:2285` / `:2409` | `disable_preemption()` → 建 L3 循环 → `enable_preemption()` | 计数 0→1→0，成对恢复 |
| `pmap.c` / `pmap_internal.h` 锁路径 | `pmap_lock_preempt()` 内 `mp_disable_preemption()`，`pmap_unlock()` 内 `mp_enable_preemption()`（`pmap_internal.h:304,324,401-415`）；`pmap_tt_allocate` 在 `pmap_unlock` 后才进慢路径（pin `pmap.c:3631-3634`） | 慢路径调用时计数恢复 0 |
| `vm_resident.c:1087` | `kernel_startup_initialize_upto(STARTUP_SUB_PMAP_STEAL)`（在 `vm_page_bootstrap` 内） | **`startup_phase` 设为 5（`STARTUP_SUB_PMAP_STEAL`，`startup.h:59-66`）**，且 5 < `STARTUP_SUB_EARLY_BOOT(17)`（`startup.h:79`，按枚举顺序 0..17 计） |
| `sched_prim.c:7495-7499` | `preemption_enabled()` = `get_preemption_level()==0 && ml_get_interrupts_enabled()` | level 0 但中断仍屏蔽 → **FALSE** |
| `pmap_data.h:1777-1781` | `pmap_is_preemptible()` = `preemption_enabled() \|\| (startup_phase < STARTUP_SUB_EARLY_BOOT)` | **TRUE**（第二项 5<17） |

工作线程上下文：此时仍是 `arm_init` 的 boot thread，`kernel_bootstrap()` 尚未创建 `kernel_bootstrap_thread`（`startup.c:424-585`，创建在很后面的 `kernel_thread_create`），调度器未启动；但 `current_thread()` 非空（`arm_init.c:467-479`），`pmap_pages_alloc_zeroed` 置 `TH_OPT_VMPRIV` 的写操作可用。`kernel_startup_initialize_upto(STARTUP_SUB_PMAP_STEAL)` 实际执行的回调只有 `vm_map_steal_memory()`（使用静态数组 `zone_early_pages_to_cram`，不调用 `pmap_steal_memory`，见 `zalloc.c:439,10587-10622`）、`cpu_data_startup_init()`（`pmap_steal_memory`，见 `cpu_common.c:721-747`）、`socd_client_init()`（可早退），以及 `lock_rw`/`lock_group` 等 LOCKS/TUNABLES/KPRINTF 项；这些均不改变 `startup_phase`（只由 `kernel_startup_initialize_upto` 设在 `:409,420`）或 `preemption_count`/DAIF。`lck_*_init` 等不调用 `pmap_tt_allocate`。

### 3.2 `vm_page_wait` 在 `vm_page_free_count=0` / `vm_page_free_target=0` 的实际行为

- `vm_page_free_count`：定义于 pin `vm_resident.c:344`（BSS 零初值）。`pmap_startup()` 在 `vm_pages=pmap_steal_freeable_memory(...)`（pin `:1453`）**返回之后**才进入 `vm_page_init`/`vm_page_release_startup` 循环（`vm_resident.c:1586,1594`），`vm_page_release_startup()` 仅在 `:3966` 自增 `vm_page_free_count`。在 `pmap_steal_freeable_memory` 的 `pmap_enter` 内，`vm_page_free_count` 恒为 **0**。
- `vm_page_free_target`：定义于 pin `vm_resident.c:489`（初值 0），只在 `vm_pageout.c:3869-3877`（`vm_pageout_scan` 的页回收参数初始化，远晚于 `vm_page_bootstrap`，需 `kernel_bootstrap_thread`/scheduler 初始化）赋值。此刻恒为 **0**。
- `pmap_pages_alloc_zeroed()`（pin `pmap_data.c:1276-1398`，`#else /* XNU_MONITOR */` 分支）：
  1. `if (!pmap_is_preemptible()) return KERN_RESOURCE_SHORTAGE;`（`:1314-1316`）——此处为 TRUE，不早退；
  2. `self->options |= TH_OPT_VMPRIV;`（`:1325-1326`）；
  3. `while ((mem = vm_page_grab()) == VM_PAGE_NULL) { if (options & NOWAIT) break; VM_PAGE_WAIT(); }`（`:1333-1339`）。
- `vm_page_grab()`（pin `vm_resident.c:3345-3440` 附近）：先查每 CPU `free_pages` 空，`vm_delayed_count==0`，持锁后因 `TH_OPT_VMPRIV` 进入全局 free 队列分支，在 **`:3357` `while (vm_page_free_count == 0)`** 内 `vm_free_page_unlock(); VM_PAGE_WAIT(); vm_free_page_lock();`。
- `VM_PAGE_WAIT()` = `vm_page_wait(THREAD_UNINT)`（pin `osfmk/vm/vm_page_internal.h:543`）。`vm_page_wait`（pin `vm_resident.c:3992-4110`）：
  - `is_privileged = current_thread()->options & TH_OPT_VMPRIV` = TRUE；
  - `if (is_privileged && vm_page_free_count)` = `TRUE && 0` 为假（`:4009-4012`）；
  - **`if (vm_page_free_count >= vm_page_free_target)` = `0 >= 0` 为真 → `vm_free_page_unlock(); return TRUE;`（`:4014-4016`）**；
  - 后续 `is_privileged` 分支/`assert_wait`（`:4088`）/`thread_block`（`:4106`）/`lck_mtx_sleep_with_inheritor`（`:4081`）均不执行。
- 因 `VM_PAGE_WAIT()` 立即返回 TRUE，`vm_page_grab` 的 `while (vm_page_free_count==0)` 永远循环，反复释放/获取自旋锁并调用 `vm_page_wait`，形成 **CPU 热自旋死循环**；`pmap_pages_alloc_zeroed` 永不返回，`pmap_tt_allocate` 永不到 `code=10`；屏幕最后绘制 `code=9`（绘制发生在调用 `pmap_pages_alloc_zeroed` 之前）后无任何新码出现。
- 外部行为补充：若 `pmap_is_preemptible()` 为 FALSE（例如若某路径在 `STARTUP_SUB_EARLY_BOOT` 后且关抢占/屏蔽中断时调用），`pmap_pages_alloc_zeroed` 会立即返回 `KERN_RESOURCE_SHORTAGE`，`pmap_tt_allocate` 的 `while` 循环会在其 `:3642-3647` 调用 `VM_PAGE_WAIT()`；同样因 `0>=0` 立即返回 TRUE，会变成 `pmap.c:3642` 外层热自旋。RAPHAEL 实际是前一条（TRUE，卡在 `vm_resident.c:3357` 内部）；两者都不会到达 `code=10`，但本报告通过上述状态追踪确认实际分支为 TRUE，因此不需要修改 `pmap_is_preemptible`。

---

## 4. Q4：正式根因修复方案对比与推荐

### 4.1 不变量

XNU 早期启动契约（pinned `arm_vm_init.c:2287-2333` 注释 + `pmap.c:2349-2357` + `vm_resident.c:1237-1383`）：
> 在 `vm_page_bootstrap`/`pmap_startup` 释放 `vm_pages` 到空闲队列之前，任何通过 `pmap_enter`/`pmap_map_bd`/`ml_io_map` 建立的内核 VA 映射都必须落在 `arm_vm_init` 已预建的 L2/L3 静态页表覆盖区内；因为一旦缺 L3 表，`pmap_expand`→`pmap_tt_allocate` 需要从 VM 物理空闲队列取页，而此时 `vm_page_free_count=0` 且 `vm_page_free_target=0`，`vm_page_wait` 立即返回 TRUE 导致热自旋死锁。

本卡观测到的 126.109 MiB 预算正是违反该不变量：`va_l1_end` 的 122 MiB 启发式加上最后整 twig 得到 128 MiB，而 guard 8 次重复 `ml_io_map` 同一 framebuffer 单这一项就消耗 77.125 MiB。正式 `main` 无这些观测调用时为 48.984 MiB，留有 ~70 MiB 余量（本阶段不会死锁），但一旦后续新增任何 pre-KMEM `ml_io_map` 或观测插桩，同样会复发；且 bootloader 未填写 `boot_args.Video` 使 `arm_vm_init` 的 framebuffer 预算项为 0，也是契约不完整的一面。

### 4.2 方案对比

| 方案 | 改动文件（合入 `main` 时） | 是否有 `board.toml` 出处支撑 | 对已通过阶段的影响 | 是否根因修复 / 主要风险 | 结论 |
| --- | --- | --- | --- | --- | --- |
| **A. 观测分支复用一次性 framebuffer 映射** | 仅 guard 实验分支 `core/0007`（`arm_init.c` 的 `raphael_arm_init_bar_impl` 增加 `static` 缓存 VA；`raphael_post_step` 已有 `ps_fb` 缓存模式） | 不需要（纯观测插桩） | 不改 `main`/XNU；guard 的 7 次重复 `ml_io_map` 从 77.125 MiB 降为 9.64 MiB，恢复正式预算 | **是**：直接消除实验分支 77.125 MiB KVA 泄漏；但不增加内核本身对 pre-VM 映射的鲁棒性，且属观测分支专用，不应合 `main` | 可选（若只修 guard 观测且保持 `main` 零 XNU 改动，这是最小修复） |
| **B. 扩大 `arm_vm_init` 的静态 L3 预建窗口** | `osfmk/arm64/arm_vm_init.c` 单文件：在 pin `:2296-2298` 的 `va_l1_end` 计算中增加 `ARM_TT_L2_SIZE`（32 MiB）预留（或在 L3 循环后追加 `L3 预建` 覆盖早期 VM 预算），使 `va_l1_end` 154 MiB→向上按 twig 实际覆盖 160 MiB | 不需要物理参数出处；基于 pinned XNU 自身的 pre-VM 静态 L3 设计（`arm_vm_init.c:2287-2333`）与 `pmap_steal_memory` 需求；可在 `pins/xnu.toml` 补锚点（非必须） | `arm_vm_init` 内新增 1 张 16 KiB L3 页（`alloc_ptpage(FALSE)` 从 `avail_start` 取一页，`first_avail`/可用物理内存少 16 KiB，`npages` 可能不变或减 1），既有 0..128 MiB 页表项行为零变化；`arm_init`/bringup 其余阶段仍按原序执行，只影响之前已通过的 `arm_vm_init` 内部页表建表阶段，需随后 L5 复验 | **是**（直接恢复“pre-KMEM VA 必须落在静态 L3 覆盖”契约，且最小单变量、无新池/锁/运行时路径；即便未来再增 pre-KMEM 消费也有余量）。风险：仍是有限窗口，若未来 pre-KMEM 需求 >160 MiB 需继续调预算；分配多 16 KiB L3 页需确认 `avail_start`/`sane_size` 账面（无功能风险，`max_mem` 只是统计） | **推荐作为下次 L5 单变量验证的正式根因修复** |
| **C. 在 `pmap_bootstrap` 预填 `kernel_pmap->tt_entry_free`（静态 PTD 页）** | `osfmk/arm/pmap/pmap.c`、`osfmk/arm64/arm_vm_init.c`（新增静态页分配/PTD/PVH 初始化与链表挂接） | 不需要 | 会改变 `pmap_bootstrap` 后的 `pmap->tt_entry_free` 非空状态与 PTD/PVH 记账；需确保 `pmap_init_pte_page(...,alloc_ptd=FALSE)` 不 panic（PVH 必须已 PTDP）、列表指针不污染表内容、ledger 平衡 | 治标性补池：只能挡住有限次数缺失（如预填 1–4 张），无法覆盖任意后续 `ml_io_map` 爆量；新增早期页表生命周期状态，回归面大；且与上游“预建 L3 即避免早期 `pmap_expand`”的架构相悖 | 不推荐 |
| **D. 填充 `boot_args.Video`（用 `board.toml [display]` 的 fb 几何）** | `boot/darwin/src/darwin_xnu.c` / `boot/darwin/include/xnu_boot_args.h` / `boot/integrate.py`（从 `board.toml [display]` 的 `early_fb_width/height/stride/base` 填 `Video.v_height/v_rowBytes` 等） | **有**：`boards/raphael/board.toml` `[display]` `early_fb_width=1080, early_fb_height=2340, early_fb_stride=4320, early_fb_base=0x9c000000, early_fb_size=0x02400000`，来源已登记 | 显著改变 `PE_init_platform(FALSE)` 拷贝到 `PE_state.video` 的字段与 `PE_create_console()` 的 `v_display`/图形 console 路径（可能触发未验证的 `PE_initialize_console(kPEGraphicsMode)`）；同时 `va_l1_end += round_page(2340×4320)=0x9A4000` 使预算 122→132 MiB，最后 twig 变 160 MiB | 间接且副作用面大（Video ABI 测试现断言全零；`v_baseAddr` 等驱动/console 消费者未验证），不是最小修复 | 暂不推荐（可作后续独立卡，需先证实 PE console 路径安全） |
| **E. 改 `xnu_owned_size`/`mem_size`/`vstart` 布局** | `boards/raphael/board.toml` / `boot/integrate.py` / `arm_vm_init.c` | `xnu_owned_size=0xbe000000` 已有 `spec:docs/ARCHITECTURE.md#A.1` 出处，但“增大以扩大 L3 预算”没有物理 RAM 依据 | 会改变 `mem_size`、physmap、`avail_end`、npages 等全链账面，可能违反 `[memory].physical_ram` 与 RAM 探测事实 | 否：`mem_segments` 只按 256 MiB 段数增长且 `vstart` 被 `ROUND_TWIG` 对齐，改物理内存参数来调 KVA 窗口属语义滥用/症状补偿 | 否决 |
| **F. 修改 `pmap_tt_allocate`/`pmap_pages_alloc_zeroed`/`vm_page_wait` 死等行为（如返回 shortage 或 panic）** | `pmap.c`/`pmap_data.c`/`vm_resident.c` | 无 | 改变通用 VM/pmap 语义，可能影响后续所有页表分配/页回收；`pmap_enter` 外层 `pmap_enter_options_addr` 对 `KERN_RESOURCE_SHORTAGE` 仍 `do..while` 无上限重试，单纯改返回值会变成外层死循环或提前 panic，不能使启动成功 | 否：症状补偿/掩盖，禁止 | 否决 |

### 4.3 推荐修复与 L5 单变量验证

- **主推方案 B**：在 `osfmk/arm64/arm_vm_init.c` 的动态区 L3 预建预算处增加一个 32 MiB twig 预留（最小 diff 思路）：
  - 在 pin `:2296-2298` 的 `va_l1_end` 计算之后（`va_l1_end` 2 MiB 对齐之前或之后均可，建议在加 Video 项之后）增加 `va_l1_end += ARM_TT_L2_SIZE;`（等价于 `(1 + ... )` 多一个 twig；`ARM_TT_L2_SIZE=0x02000000`）。
  - 对 RAPHAEL `mem_segments=12`：预算 `122+32=154 MiB`（2 MiB 对齐后 154 MiB）→ L3 循环分配 5 张 32 MiB L3 页，实际覆盖 `[vstart, vstart+160 MiB) = [0xFFFFFE0008000000, 0xFFFFFE0014000000)`；exp24 最坏需求 `126.109375 + 9 MiB = 135.109 MiB < 160 MiB`，正式 `main` 58 MiB < 160 MiB。只需多 1 页 16 KiB L3 + 1 个 L2 项，既有 `[0,128) MiB` 页表项不变。
  - 该单变量改动直接作用于 `arm_vm_init` 已通过阶段的页表预建循环：预期观测分支 L5 从 `code=9`/`val8=30` 推进到 `pmap_steal_freeable_memory` 返回后的 `code=13`（以及内部 `code=12`、后续 `code=14/15/16`）；正式 `main`（若把该补丁合入）在 L5 应顺利跨过 `pmap_startup` 并继续后续 bring-up。
- **对照/备选方案 A**（若主控希望本轮只验证“去掉 guard 的 77.125 MiB 重复映射是否就足够”，且暂时不想改 XNU 页表几何）：在 guard 观测分支 `core/0007` 的 `raphael_arm_init_bar_impl` 中把 framebuffer `ml_io_map` 结果缓存为 `static`（与 `raphael_post_step` 的 `ps_fb` 相同），只映射一次；guard 预算回到正式 `main` 的 48.984 MiB 量级（加缓存后总 guard 仍约 48.984+9.64=58.6 MiB < 128 MiB），预期同样跨过 `code=13`。该方案改动只影响观测插桩、不合入 `main`，属于对实验分支自身 bug 的根因修复；若主控要求正式内核侧修复，则选方案 B。
- 不建议在同一次 L5 中同时改 A 与 B（多变量叠加，无法区分是消掉 77 MiB 还是扩窗起作用）；建议先按主控目标二选一作为单变量。

---

## 5. 主机模型测试覆盖（`tests/test_pmap_early_tt_model.py`）

模型与断言均使用纯 Python 标准库、离线、不读取 `/tmp` 固定文件；其中少量契约测试只读 `<REPO>` 内 `kernel/patches`、`boards/raphael/board.toml`、`drivers/...` 源文件校验常量同源：

1. **页表几何与池**：`PAGE_SIZE=0x4000` / `pt_attr_page_size=0x4000` → 每 16 KiB 页 1 个 `tt_entry`、0 个拆分余项；对照 `PAGE_SIZE=16 KiB`/`leaf=4 KiB` 会拆成 4 子表（3 余项）说明为何该路径在 RAPHAEL 不适用；`free_tt_list`/`free_page_size_tt_list` 与 `tt_entry_free` 初值空。
2. **L3 覆盖与 `virtual_space_start` 预算**：
   - guard 预算闭式 = `0x7E1C000 = 126.109375 MiB`，`cov_end=0xFFFFFE0010000000`，`vs=0xFFFFFE000FE1C000`，`first_missing_iter=122`，`val8=30`（精确复现 exp24 L5）；
   - 正式 `main` 预算 = `0x30FC000 = 48.984 MiB`，`vm_pages` 最多 576 页（9 MiB），结束偏移 <128 MiB（约 70 MiB 余量），断言本阶段不越界；
   - 方案 B 加 1 twig 后覆盖 160 MiB，断言 guard 与 main 都满足不变量。
3. **`pmap_pte`/`pmap_expand` 分支**：模型分别构造 L2 表项 `EMPTY`、`TABLE`、`BLOCK`，断言 `pmap_pte` 在 `TABLE` 返回 L3 槽指针（任意 PTE 值均非 NULL）、在 `EMPTY` 与 RELEASE `BLOCK` 返回 NULL；断言 `pmap_expand` 无专门 block split，命中 `pmap_tt_allocate`。
4. **可抢占性与 `VM_PAGE_WAIT`**：模型断言 `startup_phase=5 < EARLY_BOOT=17` 使 `pmap_is_preemptible()==True`（即使 `preemption_enabled()==False`）；`vm_page_wait` 在 `free_count=0,target=0` 立即返回 TRUE 并进入 `vm_page_grab:3357` 热自旋路由，而非 `assert_wait/thread_block`；断言 `code=10/11` 不可达。
5. **变异负例（3 个）**：在 `tempfile` 创建测试模块的临时副本并替换一个关键模型常量/条件，在子进程只运行对应纯测试方法，断言 `returncode != 0`：
   - 将 `GUARD_FB_MAPS` 8→7：`first_missing_iter==122`/`val8==30` 断言失败；
   - 将 `VM_PAGE_FREE_TARGET_EARLY` 0→1：`vm_page_wait` 立即返回 TRUE 断言失败；
   - 将 `EXTRA_TWIGS_FOR_EARLY_RESERVE` 1→0：方案 B 覆盖 160 MiB 断言失败。

## 6. 未测/遗留

- 本卡纯主机静态取证与模型测试，未执行真机 L5；方案 B 的 L5 验证（观测分支 `code=13/14/15/16`）留给主控在单变量 RAM-only 队列中执行，并按授权不触机、不写闪存。
- `boot_args.Video` 真实字段与 `PE_create_console` 图形 console 路径未改、未测；方案 D 仅列为备选未推荐。
- 真机 `topOfKernelData` 在 exp24 打包 layout 为 `0x81d68000`（本报告采用），若后续内核尺寸变化导致 `ROUND_TWIG` 跨过 32 MiB 边界，`vstart` 偏移会变但相对 L3 覆盖长度（128/160 MiB）及预算逻辑不变；模型保留该边界参数验证（`vstart` 可参数化）。
- `pmap_expand` 对 L2 block 的 RELEASE 覆盖行为（非本卡死锁路径）是独立潜在缺陷，建议后续另立卡评估是否需要在 `pmap_expand` 显式拒绝/拆分 block。
