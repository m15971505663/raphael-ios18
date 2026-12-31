# T-M1-PRE-03 — PRE-MORTEM B3/E2 早期日志盲区取证与最小日志出口方案

- **任务**：`T-M1-PRE-03`（`docs/PRE-MORTEM.md` B3/E1/E2/F2：`arm_init` 蓝标后到 `bsd_init`
  `net_init_run()` 启动 USB ECM/UDP 5140 之间没有内核日志输出；若 retry-10 越过蓝标后
  panic/挂死只能看到屏幕色块或黑屏）。本文为主机只读取证与提案，**不改任何代码/补丁/配置**。
- **基线 pin**：
  - XNU：`pins/xnu.toml [xnu]` commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`
    （`xnu-11215.81.4`）。文中 `osfmk/...`、`pexpert/...`、`iokit/...` 行号均指该 pin
    （本仓补丁新增/修改处同时给出 `kernel/patches/xnu-11215.81.4/...` 补丁文件行号；
    补丁应用后的行号会偏移）。
  - Linux mainline：commit `adc218676eef25575469234709c2d87185ca223a`（v6.12）。
  - raphael-dts：commit `59220a048d04516e7fe1dfc094507930166a1e60`（LineageOS 22.2）。
  - 主机只读方式：XNU 用 `git --git-dir=<bare> show/grep`（未 checkout/fetch/gc/写锁）；
    Linux/DTS/GENI 源码用 pinned commit 的 raw API 下载到 `/tmp` 本卡临时目录核对后删除
    （清理记录见证据 `logs/`），不提交任何上游源码。
- **模型/测试**：`tests/test_early_console_model.py`（闭式几何/环模型 + 逐格逐像素/逐行
  独立参考实现互验 + 4 个模型变异负例，14 项 unittest）。

---

## 1. 结论摘要

1. **`0x9c000000` 的 VA 可用性分两段，不是全程可用**：
   - **`arm_init` 入口蓝标点（`arm_vm_init()` 之前）**：可用。`start.s` 用 32 MiB L2
     block 建立了覆盖 `[kernel header, physBase+physMemSize)` 的 TTBR0 V=P 恒等映射
     （`osfmk/arm64/start.s:560-583,585-619`，`create_l2_block_entries` 32 MiB 步进
     `osfmk/arm64/start.s:396-411`、`create_bootstrap_mapping` `:425-445`），
     pinned `core/0001` 把 `raphael_early_stage_mark_xnu_entry()` 放在 `arm_init()`
     入口、`arm_vm_init()` 之前（`core/0001-...patch:437-450`），直接以
     `(volatile uint32_t *)RAPHAEL_EARLY_FB_BASE` 写屏（
     `drivers/common/early-stage/src/raphael_early_stage.c:519-530`）。retry-10 暂定
     `gPhysBase=0x80000000`、`xnu_owned_size=0xbe000000`（`boards/raphael/board.toml:50-59`），
     映射上界 `0x13e000000` 覆盖 `0x9c000000`（32 MiB 对齐）。该映射是 Write-Back
     cacheable（`start.s:674-699` MAIR、`osfmk/arm64/proc_reg.h:1614-1621`
     `ARM_TTE_BOOT_BLOCK`），现有 marker 写后执行 `dc civac`/`dsb sy`/`isb` 清到 PoC
     （`raphael_early_stage.c:476-517`）。
   - **`arm_vm_init()` 之后**：**低恒等地址 `0x9c000000` 的映射被撤销，不能再直接解引用**。
     `arm_vm_init()` 末尾 `set_mmu_ttb_alternate(cpu_ttep)` 切换 TTBR1 到内核 pmap
     （`osfmk/arm64/arm_vm_init.c:2180`；`osfmk/arm64/machine_routines_asm.s:270-282`
     `msr TTBR1_EL1`），随后 `set_mmu_ttb(invalid_ttep)` 把 **TTBR0 指向 invalid 表**
     （`arm_vm_init.c:2184`；`machine_routines_asm.s:290-300` `msr TTBR0_EL1`），注释明确
     "From here on out, we're off the bootstrap translation tables."（`:2192`）。
     同时 `flash_mmu_tlb()`/`kva_active = TRUE`（`:2186-2187`）。因此 `arm_vm_init()`
     之后到 `bsd_init` 前要用 `ml_io_map(0x9c000000, size)` 重新建立高 VA 映射（
     `osfmk/arm64/machine_routines.c:1788-1794`、`osfmk/arm/io_map.c:88-135`；早期
     `startup_phase < STARTUP_SUB_KMEM` 走 `pmap_map_bd` `:101-115`，`arm_init` 内
     `startup_phase` 为 `STARTUP_SUB_LOCKS` 或 `STARTUP_SUB_KPRINTF`，均小于 KMEM：
     `osfmk/kern/startup.h:58-67`、`osfmk/arm/arm_init.c:484-485,580`、`osfmk/kern/startup.c:262-284`）。
     现有 `drivers/board/raphael/bringup` 已经这样做了：
     `raphael_bringup.c:47-63` 用 `ops->map_mmio`（`raphael_xnu_glue.c:27-43` → `ml_io_map`）
     映射同一物理区并保存 view，后续 `bringup_stage_show()`（`:65-70`）写屏。该早期
     `pmap_map_bd` 默认属性为 `CACHE_ATTRINDX_DISABLE`（非 cacheable/non-buffered，
     `osfmk/arm/pmap/pmap.c:1942-1944,1947-1951`），不需要 `dc` 清理。
2. **UART 现状：本机无已证实可用的空闲调试串口**。raphael overlay 使能的 QUPv3 UART 只有
   `qupv3_se12_2uart`（`0xa90000`，`GCC_QUPV3_WRAP1_S4_CLK`，`boards/raphael/board.toml:898-921`）
   和 `qupv3_se13_4uart`（`0xc8c000`，`GCC_QUPV3_WRAP2_S3_CLK`，4 线 HS UART）。前者是
   **WCN3990 蓝牙 HCI 口**（`xiaomi-sm8150-common.dtsi:21-39` 启用并挂 `qca,wcn3990`；
   vendor `sm8150.dtsi:53-56` 把 `serial0` 指向它）；后者虽 `status = "ok"`（同文件 `:54-56`）
   但无证据表明其引脚引出/电平/是否被其它外设占用。GENI UART 直接 MMIO TX 还需 SE 时钟、
   wrapper `m-ahb`/`s-ahb` 时钟、pinctrl 与 `geni_se_init`/`ser_clk_cfg` 配置（见 §2.5），
   M1 早期没有相应时钟/pinctrl 驱动，且 XNU 自带 `serial_init()` 只支持 Apple 串口驱动，
   在无 `/defaults serial-device` 时直接返回 0（`pexpert/arm/pe_serial.c:802-805,847-869`）。
   **判决：方案 B 当前不具备可实施前置，且写蓝牙口有打到 WCN3990 RX 的风险。**
3. **DRAM 保留/回读（方案 C）：未闭环**。`0x9c000000` 有 bootloader 保留证据
   `cont_splash_region`（`raphael-dts:arch/arm64/boot/dts/qcom/sm8150.dtsi:687-690`，36 MiB），
   另有 `disp_rdump_region` 同址（`:692-695`）与 `ramdump_fb_region@af000000`
   （`xiaomi-sm8150-common.dtsi:521-526`）；但 pinned mainline/vendor `sm8150.dtsi`
   `reserved-memory` 中没有 `ramoops`/`pstore`/panic 区定义。更关键的是 XNU arm64 paniclog
   需要一个 `/pram` 节点或 `PLATFORM_PANIC_LOG_PADDR` 才能建立 `gPanicBase`：
   `pexpert/arm/pe_init.c:108-195`（`check_for_panic_log()` 在 `:137-139` 找不到 `pram`
   直接返回；`gPanicBase=0` 初值 `:79`），`osfmk/kern/debug.c:505-520` `debug_log_init()`
   在 `!gPanicBase` 时只打印错误并返回，保持 `debug_buf_base=NULL`/`debug_buf_size=0`
   （`:293-295`），`debug_putc()` 随即空操作（`:1808-1817`）。D22AP 派生 ADT 在本仓
   `boot/adt` 中无 `pram` 节点生成代码（全仓 grep 无结果），故 panic 文本既不会落
   DRAM 保留区，也不会进任何持久缓冲。fastboot 侧回读通道未验证且红线禁止
   `fastboot fetch`（`docs/ARCHITECTURE.md:461,483`）；warm-reset DDR 保留、ABL 擦除
   范围也均未实测。**判决：方案 C 当前无闭环证据，不作推荐。**
4. **推荐方案：方案 A —— 复用现有连续 splash framebuffer 映射与 T-M1-33 12×20 单元网格，
   做唯一、常开的早期屏幕日志环栏（纯 ASCII/十六进制字形，转发最近 ≤20 行）**。
   蓝标前用 `0x9c000000` 恒等 VA + `dc civac`；`arm_vm_init()` 之后复用/提前挂接
   `ml_io_map()` 得到的非缓存 IO view。无需新 boot-arg/诊断开关（硬规则 3），不改
   `daily`/`recovery` profile。retry-10 镜像保持不变（见 §4.4）。

---

## 2. 关键取证（带精确来源）

### 2.1 现有阶段色/写屏与补丁覆盖

- boot chain 与 XNU 入口色共用 `drivers/common/early-stage`：色表与 BGRX 编码在
  `drivers/common/early-stage/include/raphael_early_stage.h:35-124`、
  `src/raphael_early_stage.c:27-40,111-225`；写整帧 `fill_rgb` `:116-129`，失败条带
  `:131-147`，矩形 `:149-164`，故障页 12×20 网格 `:405-465`；AArch64 缓存清理仅用于
  `arm_init` 入口 marker（`:476-517`）。
- XNU 入口玫瑰色：`core/0001-...patch:683-708` 在开源 `osfmk/arm64/start.s` 的
  `_start` 用物理 V=P 4 字节 store 填充 `[0x9c000000, 0x9c9a3f80)`（MMU/缓存关闭，
  Device-nGnRnE，无需 cache 维护）。
- `arm_init` 蓝标：`core/0001-...patch:432,437-450` 在 `arm_init()` 入口
  （`arm_setup_pre_sign()` 后、`PE_init_platform()`/`arm_vm_init()` 前）调用
  `raphael_early_stage_mark_xnu_entry()`；该函数在 `raphael_early_stage.c:519-530`
  直接用低 VA `0x9c000000` 打开 board view，写 `XNU_BOOT_ARGS` 蓝并清整个活动帧缓存。
- 外部 bringup 钩子：`core/0001-...patch:484-500` 在 `arm_vm_init()`/timebase/console
  初始化之后、`machine_startup()` 前调用 `raphael_kernel_bringup(args)`；它已经在
  `arm_vm_init()` 之后用 `ml_io_map` 重新映射了同一 framebuffer（`raphael_bringup.c:47-63,189-190`）。
- **现有补丁面**：`kernel/patches/xnu-11215.81.4/core/` 只有 `core/0001` 修改
  `osfmk/arm/arm_init.c` 与 `osfmk/arm64/start.s`；`core/0002/0003/0004/0005` 只改
  `bsd_init.c` 及 HFS/UFS 相关文件；`core/0006` 只改 `bsd/kern/kern_mib.c`。**没有任何
  现有补丁修改 panic/异常输出、`arm_vm_init.c`、`pe_serial.c` 或早期 console。**

### 2.2 `0x9c000000` 虚拟映射时间线

| 时刻 | 映射状态 / 可用 VA | 依据 |
| --- | --- | --- |
| `_start` 玫瑰 marker（`start.s` 开头） | MMU/缓存关闭；物理 V=P 写 `0x9c000000` 可见 | `core/0001:683-708`；`core/0001` 注释说明 boot chain 不写 SCTLR/TCR |
| `start_first_cpu` 建 bootstrap 表后、MMU 开启前 | 建 TTBR0 V=P L1/L2 表，覆盖 `[kernel header, physBase+memSize)`，32 MiB block；TTBR1 建 KVA 表；随后 `TCR_EL1`/TTBR0/TTBR1/MAIR 设置，`SCTLR_EL1_DEFAULT` 打开 MMU/caches | `osfmk/arm64/start.s:560-583,585-619,651-672,674-699,746-749,795-813`；块表步进 `:396-411` |
| 蓝标：`arm_init()` 入口（`core/0001` 注入点） | **可用**：TTBR0 V=P 恒等映射仍生效，`0x9c000000` 在 `[kernel header, physBase+memSize)` 内（`0x81004000..0x13e000000`）；Write-Back cacheable，写后必须 `dc civac`/`dsb sy`/`isb` | `core/0001:437-450`；`raphael_early_stage.c:476-530`；`proc_reg.h:1614-1621` |
| `arm_init()` 内 `arm_vm_init()` 之后 | **低 VA 不可用**：TTBR1 切到 `cpu_ttep`，TTBR0 切到 `invalid_ttep`，bootstrap 表弃用；`physmap` 以高 VA 映射 PA `[gPhysBase, +real_phys_size)`，`physmap_base` 从 `VM_MIN_KERNEL_ADDRESS` 向下按 L1 条目数分配并加 slide（此时 `ARM_LARGE_MEMORY=1, XNU_MONITOR=0`）；对保留区 PA 使用 `ml_io_map()`（早期 `pmap_map_bd` 非缓存 IO），不要直接解引用 `0x9c000000` | `arm_vm_init.c:1848-1927,2009-2017,2179-2192`；`machine_routines_asm.s:270-282,290-300`；`machine_routines.c:1788-1794`；`io_map.c:88-135`；`pmap.c:1919-1995` |
| bringup（`raphael_kernel_bringup()`，现有钩子）及后续 `arm_init`/`bsd_init` 前 | 可用：`raphael_bringup.c:47-63` 已用 `ml_io_map(0x9c000000, 0x9a3f80)` 得到 view；`io_map.c:101-115` 早期路径 `pmap_map_bd` 为非缓存 IO，无需 `dc` 清理；`startup_phase` 此时 `< STARTUP_SUB_KMEM` | `raphael_bringup.c:47-63,189-190`；`raphael_xnu_glue.c:27-43,55-64`；`startup.h:58-67` |
| `bsd_init` `net_init_run()` 之后 | USB ECM/UDP 5140 开始可发送既有 `kernel-log` ring；此前只有 ring 排队 | `core/0004-...patch:44-80`；`bsd_init.c:873-878,880-913` |

补充：`phystokv()` 的 fallback 返回 `pa - gPhysBase + gVirtBase`
（`osfmk/arm64/arm_vm_init.c:377-392`），但 `gVirtBase` 的静态映射只覆盖 kernel image
到 `dynamic_memory_begin`（`arm_vm_init.c:2009`），保留区的 `0x9c000000` 在 physmap
aperture 而非该静态窗口；本仓已有并被 CI 验证的做法是 `ml_io_map`，提案沿用。

### 2.3 XNU 早期 panic/异常路径（为什么蓝标后 panic 屏幕无提示）

- `panic()`（`osfmk/kern/debug.c:1039-1046`）→ `panic_trap_to_debugger()`
  （`:1184-1275`）→ `ml_panic_trap_to_debugger()` → `DebuggerTrapWithState()`
  （`:716-757`，`TRAP_DEBUGGER` 指令进入 debugger 异常；DEVELOPMENT/DEBUG 早期
  `PE_arm_debug_and_trace_initialized()` 为假时仅 `paniclog_append_noflush()`
  `:723-736`）→ `handle_debugger_trap()`（`:1619` 起）→
  `debugger_collect_diagnostics()`（`:1342-1609`）。
- 诊断字符串输出路径：`debugger_collect_diagnostics()` `:1407-1416` 用
  `paniclog_append_noflush()`/`_doprnt(..., consdebug_putc, ...)`；`consdebug_putc`
  （`osfmk/kern/printf.c:916-926`）写 `console_write_char`、`debug_putc`、必要时
  `PE_kputc`；`paniclog_append_noflush()`（`printf.c:952-961`）用
  `consdebug_putc_unbuffered`（`printf.c:928-938`）→ `console_write_unbuffered()`
  （`osfmk/console/serial_console.c:609-616`，`disableConsoleOutput` 为真时直接返回）
  + `debug_putc` + 非 serial 时 `PE_kputc`。`PE_init_kprintf()` 在没有 serial 时
  `PE_kputc = console_write_unbuffered`（`pexpert/arm/pe_kprintf.c:57-72`）。
- **panic 持久缓冲在本机未建立**：`gPanicBase` 初值 0（`pexpert/arm/pe_init.c:79`）；
  `check_for_panic_log()` 优先用 `PLATFORM_PANIC_LOG_PADDR`（`:111-114`，RAPHAEL 未定义），
  否则要求 ADT `pram` 节点 `reg` 与 `/chosen embedded-panic-log-size`（`:116-153`），
  找不到 `pram` 立即返回（`:137-139`），`gPanicSize`/`panic_info` 保持 0/NULL。
  `PE_create_console()` 在 `arm_init.c:621` 调 `pe_init.c:537-550` →
  `check_for_panic_log()`；`machine_startup()` → `kernel_bootstrap()` →
  `machine_init()`（`osfmk/kern/startup.c:511-512`；
  `osfmk/arm/machine_routines_common.c:1451-1460`）调 `debug_log_init()`
  （`debug.c:505-520`），因 `gPanicBase==0` 仅 `printf` 错误后返回，`debug_buf_size`
  保持 0；`debug_putc()` 因此丢弃字符（`debug.c:1808-1817`）。`SavePanicInfo()`
  （`osfmk/arm/model_dep.c:932-952`）也会因 `debug_buf_size==0` 早退，且
  `paniclog_flush()`（`:954-982`）只能操作 `gPanicBase` 对应的空 buffer。
- **没有串口后端**：`serial_init()`（`pexpert/arm/pe_serial.c:807-869`）在
  `pe_arm_get_soc_base_phys()==0` 或 ADT `/defaults` 无 `serial-device` phandle 时返回 0；
  驱动匹配表只有 Apple 串口 compatible（`:802-805` 附近，PL011/dockchannel 等），
  无 SM8150 GENI UART；`arm_init.c:578-624` 中 `serial_exists=serial_init()` 为 0，
  `PE_kputc` 退回 console（视频 console 在 `PE_state.video.v_display` 未初始化时也无
  有效输出；D22AP 派生 ADT/boot_args 未证明有可用 Apple video console）。**因此蓝标后
  panic 在屏幕/串口上都不会出现可见文本。**
- **最终行为**：`debugger_collect_diagnostics()` `:1437` 调 `SavePanicInfo()`；
  `:1548-1551`/`:1597-1601` 调 `PEHaltRestart(kPEPanicDiagnosticsDone)`；
  若 `!panicDebugging` 则 `kdp_machine_reboot_type(kPEPanicRestartCPU)`
  （`debug.c:1298-1306` → `PEHaltRestart()`），否则 `panic_spin_forever()`（`:1277-1288`）。
  `PEHaltRestart()` 实现在 `iokit/Kernel/IOPlatformExpert.cpp:984-1108`：`gIOPlatform`
  为空时返回 -1（`:1094-1101`），panic 早于 IOKit platform 初始化时不会由 XNU 完成
  平台重启；`kdp_machine_reboot_type` 随后 `halt_all_cpus(TRUE)`（`debug.c:1305`）。
  设备最终依靠看门狗/外部复位；**不能假设 panic 会自动重启或留下可读日志。**
- **Hook 可行性**：`paniclog_append_noflush()` 是可拦截的最小公共点（所有 panic
  `_doprnt` 文本都经过它，但格式串与实参在 `va_list` 中）；更简单是给
  `debugger_collect_diagnostics()` 的 panic 分支加一次性摘要调用，或利用已有
  `PE_panic_hook(const char *)`（`pexpert/arm/hwtrace/hwtrace.c:487` 为空实现；在
  `debug.c:919,1223` 调用，但只传格式串 `panic_format_str`，无展开参数）。提案 A 的
  第一阶段不依赖 XNU panic 内部 hook，只转发自研 bringup/kernel-log 的文本；panic
  字符串 hook 作为第二阶段可选增量（需在 `tools/xnu-tree` 树上改补丁重 export，见 §4.2）。

### 2.4 现有 `kernel-log` ring 与 UDP 5140 位置

- `drivers/common/kernel-log/include/raphael_kernel_log.h:30-31`：固定
  `RAPHAEL_KERNEL_LOG_CAPACITY=32`、`RAPHAEL_KERNEL_LOG_TEXT_MAX=96`；
  `raphael_kernel_log_emit()` 在满时**丢弃新记录并计数**，不覆盖早期记录
  （`src/raphael_kernel_log.c:45-79`，尤其 `:58-61`）；`flush()` 按最旧→最新推送，
  sink 失败保留队列（`:121-140` 附近；README 说明）。
- `drivers/soc/sm8150/usb/src/sm8150_usb_glue.c:622-623` 才 `set_sink(&sink)`；
  `sm8150_usb_glue_poll()` 在 ECM ready 时 `raphael_kernel_log_flush()`（`:646-650`）。
  USB glue 的启动调用被 `core/0004-...patch:53-71` 放在 `bsd_init()`
  `net_init_run()` 之后（pinned `bsd_init.c:873-878,880-913`）。
- 因此蓝标后到 `bsd_init` 前：bringup 阶段记录（`raphael_bringup.c:190-200` 等）
  ——包括 `"bringup: boot_args accepted"`、各阶段成功/失败字符串——**已进入静态
  `kernel_log` ring 等待 sink**，但 XNU 自身的 `kprintf`/panic 字符串**不经过**该
  ring。ring 位于内核静态数据区，重启/掉电后不可假设保留。结论：方案 C 若要持久化
  需要另建保留区或读取 XNU panic 缓冲（本机两者都未闭环）；而方案 A 可直接读取
  `kernel-log` 最近条目（无需另造 ring）并显示到屏幕。

### 2.5 UART 候选取证（pinned DTS / GENI 驱动）

raphael 本机 UART/QUPv3 节点（vendor `arch/arm64/boot/dts/qcom/sm8150-qupv3.dtsi`）：

| 节点 | `reg` 基址/大小 | compatible | clock | pinctrl 状态引用 | overlay `status` |
| --- | --- | --- | --- | --- | --- |
| `qupv3_se4_2uart`（注释 GNSS UART, CDP/MTP） | `0xa84000 / 0x4000`（`:398-400`） | `qcom,msm-geni-serial-hs`（`:399`） | `GCC_QUPV3_WRAP1_S1_CLK` + `WRAP_1_M/S_AHB_CLK`（`:402-405`） | `qupv3_se4_2uart_default/active/sleep`（`:406-409`） | `"disabled"`（`:412`），无 overlay 启用 |
| `qupv3_se12_2uart`（注释 Debug UART, CDP/MTP） | `0xa90000 / 0x4000`（`:418-420`） | `qcom,msm-geni-console`（`:419`） | `GCC_QUPV3_WRAP1_S4_CLK` + `WRAP_1_M/S_AHB_CLK`（`:422-425`） | `qupv3_se12_2uart_active/sleep`（`:426-428`） | **`"disabled"` 于 qupv3 dtsi（`:431`），但 `xiaomi-sm8150-common.dtsi:21-23` 覆盖为 `"ok"`；该口挂 WCN3990 蓝牙（`:26-39` `qca,wcn3990`）** |
| `qupv3_se13_4uart` | `0xc8c000 / 0x4000`（`:435-437`） | `qcom,msm-geni-serial-hs`（`:436`） | `GCC_QUPV3_WRAP2_S3_CLK` + `WRAP_2_M/S_AHB_CLK`（`:439-442`） | `qupv3_se13_*`（`:443-449`） | `"disabled"` 于 qupv3 dtsi（`:454`），`xiaomi-sm8150-common.dtsi:54-56` 覆盖为 `"ok"` |

- vendor alias：`serial0 = &qupv3_se12_2uart`、`hsuart0 = &qupv3_se13_4uart`、
  `hsuart1 = &qupv3_se4_2uart`（vendor `arch/arm64/boot/dts/qcom/sm8150.dtsi:53-56`）。
  **`serial0` 就是蓝牙口**，进一步证明不能把 `0xa90000` 当“空闲调试串口”。
- mainline v6.12 `arch/arm64/boot/dts/qcom/sm8150.dtsi` 也有内联节点：
  `uart9: serial@a84000`（`:1366-1375`，`qcom,geni-uart`、`GCC_QUPV3_WRAP1_S1_CLK`、
  `status = "disabled"`）和 `uart2: serial@a90000`（`:1445-1452`，
  `qcom,geni-debug-uart`、`GCC_QUPV3_WRAP1_S4_CLK`、`status = "disabled"`），
  wrapper `qupv3_id_1@ac0000` 也是 `"disabled"`（`:1286-1296`）。mainline 同样把
  `0xa90000` 称为 debug UART，但在 raphael 板上它被 WCN3990 占用；是否占用取决于 board
  DT overlay，不能跨设备假设。
- **GENI UART TX 前置条件（pinned mainline 驱动）**：
  - 时钟/电源/pinctrl：`geni_se_resources_on()` 需 `clk_bulk_prepare_enable(wrapper clks)`
    与 `clk_prepare_enable(se->clk)`，再 `pinctrl_pm_select_default_state()`
    （`drivers/soc/qcom/qcom-geni-se.c:516-554`）；wrapper 时钟为 `"m-ahb","s-ahb"`
    （`:945-952`），SE 时钟在 `qcom_geni_serial_probe()` 用 `devm_clk_get("se")`
    （`drivers/tty/serial/qcom_geni_serial.c:1677-1682`）。raphael 上有 `GCC_QUPV3_WRAP1_S4_CLK`
    与 `GCC_QUPV3_WRAP_1_M/S_AHB_CLK` 三个时钟 + pinctrl；M1 early 阶段只有 clock-rpmh
    基础设施（`raphael_bringup.c:196-`），并没有 GENI/QUP 专用驱动或时钟使能例程。
  - 初始化寄存器：`geni_se_init()` 先清 IRQ、再 `geni_se_io_init()`：读改写
    `GENI_CGC_CTRL` 置 `DEFAULT_CGC_EN`（bits 6:0，含 `SCLK_CGC_ON`/`TX_CLK_CGC_ON` 等，
    偏移 `0x28`、`qcom-geni-se.c:119,155-165,219-234`）、写 `GENI_OUTPUT_CTRL`、
    `GENI_FORCE_DEFAULT_REG`，再 `geni_se_io_set_mode()`（`:203-217`）与
    `geni_se_config_packing`/`SE_GENI_BYTE_GRAN`（`:419-482`）。
  - 波特率/时钟配置：`qcom_geni_serial_set_termios()` 先 `geni_se_get_qup_hw_version()`
    选择采样率（`UART_OVERSAMPLING=32`，>=2.5 版本减半，`:1289-1296`），用
    `get_clk_div_rate(port->se.clk, baud, sampling_rate, &clk_div)` 要求 `clk_round_rate`
    可用（`:1250-1268,1298-1305`），再写 `GENI_SER_M_CLK_CFG`/`GENI_SER_S_CLK_CFG`
    （含 `SER_CLK_EN` 与 `clk_div`，`:1313-1314,1393-1394`）。这依赖 SE 时钟频率表，
    裸机早期没有 clock framework/Opp 支持，除非 bootloader 已配置好且频率已知。
  - TX 路径：`qcom_geni_serial_setup_tx()` 写 `SE_UART_TX_TRANS_LEN`、M_CMD0
    `UART_START_TX << M_OPCODE_SHFT`（`:308-315`），轮询写单字节时
    `qcom_geni_serial_poll_put_char()` 清 `M_CMD_DONE_EN`、`setup_tx(1)`、
    `writel(c, SE_GENI_TX_FIFOn)`、`poll_tx_done()`（`:386-398`）。**FIFO 写前必须先
    有 SE 时钟/AHB 时钟与 GENI 模式/打包/命令配置；直接写 `SE_GENI_TX_FIFOn` 在
    未初始化或时钟关闭的 SE 上会无效、或触发总线/时钟域访问挂起（未实测，open-item）。**
  - **风险**：`0xa90000` 连接 WCN3990 UART RX/TX（`xiaomi-sm8150-common.dtsi:21-39`），
    把调试字节写进去可能被蓝牙芯片当 HCI 数据接收；WCN3990 的 `pm8150_l7`/
    `pm8150l_l2`/`pm8150l_l11` 供电未开或蓝牙复位时写该 UART 的影响未证。
  - **判决**：本机没有“已证实空闲置、引脚/电平/隔离已确认”的调试 UART；
    `se13_4uart` 虽在 overlay `ok`，但用途（4 线 HS UART/可能测试点）、是否实际引出
    到可接 USB-TTL 的焊盘、逻辑电平与 `pinctrl` 状态均未证实（open-item）。UART 方案
    需外接 USB-TTL 且先解决时钟/供电/pinctrl/GENI 配置，成本与风险显著高于屏幕方案。

### 2.6 DRAM 保留/回读闭环证伪（方案 C）

- 保留区证据（raphael-dts `arch/arm64/boot/dts/qcom/sm8150.dtsi:578-703`）：
  `hyp_mem`、`xbl_aop_mem`、`smem`、`removed_regions`、各 PIL/`qseecom` 区域，以及
  `cont_splash_region`/`disp_rdump_region`（`0x9c000000`, `0x02400000`，
  `:687-695`）；`xiaomi-sm8150-common.dtsi:521-526` 追加
  `ramdump_fb_region@af000000`（16 MiB）。**无 `ramoops`/`pstore`/panic region 节点。**
- XNU panic 缓冲需要 `/pram` 或平台宏 `PLATFORM_PANIC_LOG_PADDR`（见 §2.3），本仓
  `boot/adt` 未生成 `pram`，也没有 `PLATFORM_PANIC_LOG_PADDR`；因此现有 XNU 不会写任何
  持久 panic 区，方案 C 要么新增保留区定义/ADT 属性（侵入大、需证明 ABL 不擦除），
  要么另写自定义保留环。
- 回读通道：小米 fastboot 未证实支持任意内存读取；仓库红线明确禁止 `fastboot fetch`
  （`docs/ARCHITECTURE.md:461,483`；`docs/PRE-MORTEM.md:119` H3）。二次 RAM 启动读屏/
  导出 payload 会在启动时重新走 boot chain/ABL，ABL 对 `cont_splash_region` 的初始化和
   对目标区域的覆盖范围未知；进入已有系统读 `/dev/mem` 需 root 且重启可能清掉 DRAM。
  **warm reset 与 cold reset 的 DDR 保留、长按电源+音量下进 fastboot 实际复位类型
  （PMIC PON/PSCI/ABL）均未在本机实测**，不能写成“重启一定不丢”。
- **判决**：方案 C 仅停留在“有 bootloader 保留区可作候选”，缺 ADT/写区/保留证明/回读
  通道/复位语义五项闭环，且若其核心目标是“失败后看到日志”，屏幕方案 A 已在同一
  物理区上提供即时可视输出，无需等待重启。

---

## 3. 三方案对比表

| 维度 | A. 复用 early-stage framebuffer 屏幕日志 | B. SM8150 MMIO 轮询 UART TX | C. DRAM 保留环/panic 区 + 失败后回读 |
| --- | --- | --- | --- |
| MMU 映射前置 | **满足**：蓝标前 TTBR0 V=P 恒等映射覆盖 `0x9c000000`（`start.s:560-619`，`core/0001:437-450`）；`arm_vm_init` 后低 VA 撤销（`arm_vm_init.c:2180-2192`），改用已证可用的 `ml_io_map`（`raphael_bringup.c:47-63`；`io_map.c:88-135`；`pmap_map_bd` 非缓存 `pmap.c:1942-1944`） | 需先 `ml_io_map` 映射 `0xa90000`/`0xc8c000` 等 UART 寄存器；M1 已有 `ml_io_map` 能力，但需新增 UART 映射与寄存器操作（同样在 `arm_vm_init` 后可用） | 需 `ml_io_map` 映射目标保留区（若写入与 framebuffer 同址 `0x9c000000` 则同 A）；若写其他保留区需先定义/证明保留 |
| 时钟/供电/pinctrl 前置 | **无**：仅 framebuffer 写；ABL continuous splash 已持续扫描（retry-7/8/9 摄像头证据）。唯一交互：`bringup_stage_show()` 整帧填色会覆盖日志区，需在填色后重绘日志或改为只填非日志区 | **高阻塞**：需使能 GCC QUP SE 时钟（`GCC_QUPV3_WRAP1_S4_CLK` 等）+ wrapper `m-ahb/s-ahb`（`qcom-geni-se.c:516-554,945-952`）+ pinctrl（DTS `:426-428`）+ `geni_se_init` 的 `GENI_CGC_CTRL`/`GENI_FORCE_DEFAULT_REG`（`qcom-geni-se.c:219-234`）+ 采样率/`ser_clk_cfg`（`qcom_geni_serial.c:1298-1314`）；`0xa90000` 还接 WCN3990（`xiaomi-sm8150-common.dtsi:21-39`），供电/上电状态未知 | 若只用既有 `ml_io_map` + 保留区，无新硬件时序；但需 ADT/保留定义且需证明 ABL 初始化不擦除（已有 `cont_splash_region` 节点可作保留证据，但不含 panic 语义） |
| 输出可观测通道 | **成熟**：摄像头 `ffmpeg /dev/video0` 拍屏已由 retry-5b/6/7/8/9 验证（浅绿/玫瑰/蓝标色判读流程），`tools/decode-stage-fault.py` 可自动解码 12×20 网格 | **未验证**：需外接 USB-TTL，线序/逻辑电平（1.8V/3.0V?）/焊盘/是否与蓝牙冲突均未证实；主机侧无现成串口采集连接记录 | **未验证**：fastboot 无已验证任意内存读；`fastboot fetch` 红线禁止；二次 RAM boot 可能被 ABL 重写；无 pstore/ramoops |
| 对 `core` 补丁/`daily` 基线侵入 | 最小：扩展 `drivers/common/early-stage`（公共 writer/日志渲染）+ `core/0001` 在既有蓝标与 bringup 钩子附近小改（经 `tools/xnu-tree` 重 export）；不改 `daily` 配置、不新增 boot-arg；后续可选在 panic 路径增加一个摘要调用（独立卡） | 大：需新增 SM8150 GENI UART 驱动/时钟/pinctrl 路径，或硬编码寄存器序列与频率（无来源、违反硬规则 1/3），并可能触发蓝牙口冲突；不改 `daily` 也要新增驱动模块与映射 | 中到大：需新增保留区约定/ADT 属性/自定义持久环，并解决回读（payload/二次启动/已有系统读取）；若改 XNU panic 缓冲还需补 `/pram`/平台宏；侵入面大于 A |
| 失败可靠性（panic 自旋前能写完） | 高：framebuffer 写是同步、有界、无等待的 store；蓝标前沿用 `dc civac/dsb/isb`（`raphael_early_stage.c:476-499`），`arm_vm_init` 后为 Device/non-cacheable 直接可见（`pmap.c:1942-1944`）；panic 前任何时刻的日志已在屏幕上 | 低：TX 轮询需等待 FIFO/命令完成（`qcom_geni_serial.c:273-300,308-329`），panic/中断关闭时若时钟未开或 FIFO 不 ready 可能卡死或丢字节；无串口驱动支持 | 中：写入同步，但失败后能否回读依赖重启后 DRAM 保留与 ABL 不覆盖，当前未证；panic 时 XNU 不写该区（`gPanicBase=0`/`debug_buf_size=0`） |
| 主要 open-item | 1) 蓝标到 `arm_vm_init` 之间与 `arm_vm_init` 到现有 bringup 钩子之间补挂点的精确位置与异常安全；2) 字形 bitmap/反色/可读性需主机/摄像头验证；3) 整帧阶段色覆盖日志区的重绘策略；4) XNU panic 文本入环的第二阶段 hook | 1) `se13_4uart` 引脚/电平/空闲性；2) GENI 时钟/pinctrl/`ser_clk_cfg` 来源与安全悬挂风险；3) 蓝牙口供电/复位与 HCI 冲突；4) 无 XNU SM8150 serial 驱动 | 1) warm/cold reset DDR 保留率；2) ABL 对 `0x9c000000`/保留区擦除范围；3) fastboot/二次启动回读通道；4) 无 ADT `/pram`、无 pstore/ramoops；5) 长按进 fastboot 的复位路径归属 |

---

## 4. 推荐的最小下一步方案（文本提案，不实现）

### 4.1 方案判决

推荐 **方案 A：早期屏幕文本日志栏**，保持唯一路径、常开（无 boot-arg/无诊断开关），
因为它在三个方案中唯一同时满足“映射已证实可用（分两段）、无需新时钟/供电/pinctrl、
已有成熟摄像头观测通道、panic 前同步可见、侵入面最小”。

### 4.2 提案要修改的精确文件与函数（后续独立立卡实施）

1. **`drivers/common/early-stage`（共享模块）**：
   - 在 `include/raphael_early_stage.h` / `src/raphael_early_stage.c` 增加内部屏幕日志
     API（名称后定），复用现有常量：
     - 几何：`origin=(RAPHAEL_EARLY_FAULT_GRID_X=60, RAPHAEL_EARLY_FAULT_GRID_Y=170)`、
       `cols=RAPHAEL_EARLY_FAULT_GRID_COLS=12`、`rows=RAPHAEL_EARLY_FAULT_GRID_ROWS=20`、
       单元 `RAPHAEL_EARLY_FAULT_CELL_WIDTH=80`×`CELL_HEIGHT=100`
       （`raphael_early_stage.h:156-163`），即 12 字符/行 × 20 行，Y 区间
       `[170, 2170)` 与 failure band `[0,128)` 不重叠且上下留白对称（现有故障页几何）；
     - 行地址：`row_base = origin_y + row*cell_h`，字节偏移按
       `FB_BASE + (origin_y + row*cell_h + dy)*4320 + (origin_x + col*cell_w + dx)*4`
       （常量来源 `raphael_early_stage_facts.h:35-42`、`board.toml:234-240`），
       每字符用 BGRX8888 编码（`raphael_early_stage.c:211-225`，`0xff000000|RGB`）；
     - 缓冲：屏幕行环容量 20（最近 20 行，覆盖最旧；与现有 `raphael_kernel_log` 32 条
       FIFO 保留最近 20 条配合），最多 12 字符/行（单字/十六进制摘要），若未来要显示更长
       文本需另立卡评估字体密度（本卡不臆造字体像素尺寸；字形 bitmap 作为新 UI 设计常量
       在实施卡中来源化，几何只依赖已来源化 cell 常量）。
   - 复用现有 `raphael_early_stage_write_xnu_entry()` 的缓存清理逻辑（或抽出仅清理
     日志区域行范围的 helper，`raphael_early_stage.c:476-499`），避免每次全帧清理。
   - `raphael_early_stage_mark_xnu_entry()`（`:519-530`）在写蓝后初始化日志栏并渲染
     ring 中已有行（此时 ring 可能为空，只显示阶段行）。
2. **`drivers/board/raphael/bringup`**：
   - 在 `raphael_bringup.c:47-63` 的 `bringup_stage_open()` 已拿到 `ml_io_map` view 后，
     把该 view 注册为屏幕日志的 post-`arm_vm_init` view（现在 `bringup_stage_fb` 是
     `static`，需新增一个内部 setter/getter 或由 `early-stage` 接收 view）；在
     `bringup_stage_show()`/`bringup_stage_fail()` 重绘时先按阶段填色、再重绘日志栏
     （或只填非日志区域），避免整帧填色覆盖日志。
   - 现有 `bringup_fail()`（`:79-84`）在画失败条带前/后把错误消息 emit 到 logger 并
     重绘日志；`raphael_xnu_glue.c:55-64` 不变。
3. **`kernel/patches/xnu-11215.81.4/core/0001`（后续经 `tools/xnu-tree` 修改原提交重
   `export`，禁止手改行号补丁，遵守 AGENTS §5）**：
   - 在 `arm_init()` 的 `arm_vm_init(xmaxmem, args)` 调用之后**紧跟**新增一个 best-effort
     外部钩子（例如 `raphael_early_stage_log_attach()`），由 early-stage 模块用
     `ml_io_map(0x9c000000, 0x9a3f80)` 建立非缓存 view；这样覆盖 `arm_vm_init` 返回到
     现有 `raphael_kernel_bringup()` 钩子（`:706` 附近）之间的窗口（期间 `serial_init`
     `PE_create_console` 等仍可能 panic）。
   - 既有蓝标调用（`:441-450`）与 bringup 调用（`:489-499`）保留；不新增 boot-arg。
   - 第二阶段（可选独立卡）：在 `osfmk/kern/debug.c` 的 `debugger_collect_diagnostics()`
     panic 分支（`:1407-1416` 附近）或 `PE_panic_hook()`（`debug.c:1223`）调用一个
     极简 `raphael_early_stage_panic_mark(const char *fmt, ...)` 或先把
     `panic` 格式串截断成 12 字符×若干行写入屏幕 ring，再进入 trap；此阶段需评估重入/
     中断关闭/栈安全性，且必须保持在 `tools/xnu-tree` 补丁树内完成。
4. **不改**：`boards/raphael/board.toml`、`boards/profiles/*`、`tools/device`、现有
   `kernel-log` USB/UDP 契约、`drivers/common/kernel-log` 的 FIFO 语义（若屏幕转发只读取
   最近条目，不改变 drop-new 语义）。

### 4.3 显示内容策略

- 内容：优先转发 `raphael_kernel_log` ring 中最近 ≤20 条记录的截断文本（12 字符/行），
  每条前可留 1 个阶段/级别标记（如 `!`/` `）；若 ring 为空，显示当前阶段码/短十六进制
  （如 `S:06` 对应 `XNU_BOOT_ARGS`），避免黑屏无信息；失败时显示 bringup 错误字符串
  尾部或十六进制错误码。暂不直接格式化任意 `kprintf`/panic 长串（需第二阶段 hook 且
  重入受限）。
- 不新增 `daily` boot-arg、不加默认诊断开关；把它做成唯一早期日志出口的常开行为
  （符合硬规则 3“一条路径，无多余开关”），并保留现有阶段色语义（日志栏与阶段色在同一
  framebuffer 不同区域，互不误判：纯色屏仍是阶段色，出现黑白格子/字符区才表示日志）。
- 可观测性编码建议沿用 `tools/decode-stage-fault.py` 的网格采样思路（12×20 网格、
  白底黑格或黑底白字）便于摄像头端自动解码；具体字形/反色属实施 UI 设计，需在实施卡
  以来源化常量登记，不在本提案硬编码无出处数字。

### 4.4 与 retry-10 的关系（重要）

- **retry-10 本身不改镜像、不换方案**：继续使用已固定 sha256 的
  `artifacts/m1-ram-align/boot-daily-run1/` 镜像（5,718,016 B，
  `24e3350441663628e4c95abe52c46bae577e7358c9effcc820b2dbbae70934a1`）做单次 RAM-only
  验证（`docs/STATUS.md:11`）。本提案**不进入 retry-10**。
- 若 retry-10 结果显示：越过蓝标（若看到蓝/后续色）但卡住、或无蓝也无 UDP/日志，则
  下一次单变量实验可按本提案（先 A 屏幕日志的最小实现）立项；当前先用摄像头阶段色+
  证据判定，不盲猜、不连续刷机。
- 后续实施验证分层（遵循 AGENTS §7）：L0 `./tools/check`（静态/新增单测）→
  L1 host C/Python 测试（`drivers/common/early-stage` + `tests/test_early_console_model.py`
  扩展）→ L2 `tools/xnu-tree verify`（若改 `core/0001`）→ L3 macOS kernel CI 编译链接
  （`-mkernel arm64e`）→ L4 boot/device 镜像双构建与 manifest 哈希 →
  L5 RAM-only 单变量真机 + ≥30 fps 摄像头抓帧验证（不写闪存）。

---

## 5. Open-item 清单（真机/硬件待证）

1. `0x9c000000` 在 `arm_init()` 蓝标点由 TTBR0 V=P 映射可写且 `dc civac` 后对 ABL 扫描
   可见已由蓝/玫瑰色间接证明（retry-8/9），但**蓝标后到 `arm_vm_init` 之间**以及
   **`arm_vm_init` 后到 bringup 钩子之间**的屏幕日志写入尚未在真机验证。
2. retry-10 是否到达蓝标、蓝标后卡在何处（`arm_init` 内哪一步）仍待真机证据；本卡未
   接触设备。
3. `se13_4uart`（`0xc8c000`）是否物理引出、逻辑电平、pinctrl 引脚与是否空闲置未证；
   `0xa90000` 接 WCN3990 的 HCI 冲突/供电未证；GENI SE/AHB 时钟在 early 阶段是否可安全
   使能、未初始化寄存器写入是否挂起未证（无 SM8150 GENI UART 驱动）。
4. D22AP 派生 ADT 是否确实无 `pram`/`embedded-panic-log-size` 属性需真机/ADT 模板确认
   （本仓 `boot/adt` 无生成代码）；若未来补 panic 区，需证明 warm reset 后 DRAM 保留、
   ABL/XBL 不擦除该区、以及存在回读通道（fastboot `fetch` 仍禁止）。
5. 长按“电源+音量下”进 fastboot 的复位路径（PMIC PON/PSCI/ABL）及 warm/cold reset
   对 DDR 内容的影响未测。
6. ABL continuous-splash 在 XNU 运行期间持续扫描并由 CPU 写可见已由阶段色证明；屏幕
   日志黑白字符在实际摄像头曝光/AWB 下的可读性与 `decode-stage-fault.py` 式解码需真机
   验证。
7. 现有 `kernel-log` ring 在 `bsd_init` pre-root-mount USB glue 启动前只排队（32 条
   上限、满后丢弃新记录），panic 字符串不进入该 ring；第二阶段 panic 摘要在 panic
   上下文的重入/栈/中断安全需独立设计与验证。
8. `retry-10` 阶段之后 `0x9c000000` 的 PA 是否会被 XNU/后续驱动（M2 display/DSI/MDP）
   重新使用或映射；本卡只读分析，不新增保留区声明。

---

## 6. 模型测试说明（`tests/test_early_console_model.py`）

- 常量全部带来源行注释（`raphael_early_stage_facts.h:35-50`、
  `raphael_early_stage.h:155-163`、`board.toml:234-240`、`raphael_kernel_log.h:30-31`）。
- **双独立实现互验**：
  - 几何：`closed_form_geometry()`（端点/闭式 `cols_max=(WIDTH-origin_x)//cw`、
    `rows_max=(HEIGHT-origin_y)//ch`、地址范围/失败条带重叠/32 位偏移）对比
    `reference_geometry()`（逐 cell、逐像素行/逐像素枚举地址，统计 min/max/数量/坐标
    范围）。覆盖 24 组边界（含 `WIDTH-origin_x` 不整除余数 39/34 边界、最后一行/列恰好
    贴边、超 1 像素、`origin_y=128/127/0` 失败条带边界、1×1 cell、空 cell 集、奇数
    cell 尺寸、逐像素小几何）。
  - 环：`closed_form_ring_state()`（切片 + 取模）对比 `reference_ring_state()`
    （固定 buffer list 逐步模拟），覆盖容量 1/2/5/20、追加 0/1/cap-1/cap/cap+1/2cap/
    2cap+1 行、非零 `start_next` 以及 `start_next=10^18+7` 的大整数不回绕。
- **4 个变异负例**（均 `assertNotEqual` 明确命中）：缺 `BPP/8` 缩放导致末像素地址差
  `1019*3`；忽略 `FAILURE_BAND_ROWS` 使 `origin_y=0` 被误判 `safe`；环 wrap 差一
  （`if cursor > capacity`）在满容量边界 `next_index=20 != 0` 且溢出时保留窗口错位；
  `cols_max` 用 ceil 使 `origin_x=1001` 误接受 1 列。
- 运行：`env -i ... /usr/bin/python3 -m unittest -v tests.test_early_console_model`，
  14 tests OK（约 0.7 s），不访问网络/仓库外文件。

---

## 7. 只读与未测声明

- 本任务只新建 `docs/early-console-options-analysis.md` 与
  `tests/test_early_console_model.py`；未修改 `kernel/patches/`、`drivers/`、
  `boards/`、`docs/PRE-MORTEM.md`、`docs/TASKS.md`、`docs/STATUS.md`、
  `docs/SUBSYSTEMS.md`、任何任务卡或其它测试。
- 未接触设备、未调用 `tools/device`、未运行 `fastboot`/`adb`、未绑定 UDP 5140；
  未合并 `main`、未 push、未打 tag。
- Linux/DTS/GENI 文件仅下载到本卡 `/tmp` 临时目录核对，完成前已删除；XNU bare git
  只读查询未写对象/引用。
