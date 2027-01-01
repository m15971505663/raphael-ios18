# T-M1-PRE-04 — SM8150 GICv3 与 ARM 架构定时器路由主机取证及最小接线方案

> 本文件为纯主机只读取证与最小接线**提案文本**，本卡不修改任何既有代码、补丁、设备树或配置。
> 配套双实现模型测试：`tests/test_gic_timer_route_model.py`。

## 0. 来源 pin、有效树行号约定与只读证据

- **pinned XNU**：`xnu-11215.81.4`，commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`（`pins/xnu.toml:15,19`）。bare 仓只读读取命令示例（报告中统一以 `<xnu-cache>` 代指缓存父目录，不写绝对路径）：
  `git --git-dir=<xnu-cache>/xnu.git show d4514f0bc1d3f944c22d92e68b646ac3fb40d452:pexpert/arm/pe_fiq.c`
- **pinned Linux mainline**：`v6.12`，commit `adc218676eef25575469234709c2d87185ca223a`（`pins/linux-reference.toml:121-127`）。DTS 统一以纯文本 `arch/arm64/boot/dts/qcom/sm8150.dtsi:行号` 引用。取证时用 `gh api -H "Accept: application/vnd.github.raw"` 拉取到 `/tmp` 本卡专属 `mktemp` 目录，摘录关键行号后已删除整个临时目录与指针文件（清理确认见证据目录 `logs/tmp-cleanup.txt`）。
- **补丁与行号基准**：仓库 `kernel/patches/xnu-11215.81.4/` 共 7 个 `core` 补丁 + 1 个 `link` 补丁。对 `pe_fiq.c`、`pe_identify_machine.c`、`pe_init.c`、`machine_routines.c`、`rtclock.c`、`sleh.c`、`locore.s`、`clock.c`、`timer_call.c`、`io_map.c`、`pmap.c`、`VMAPPLE.h` 均**无任何补丁 hunk**，下文引用这些文件时 pin 行号即有效树行号。两个例外单独区分：
  - `pexpert/pexpert/arm64/RAPHAEL.h`（新增，59 行）、`config/MASTER.arm64.raphael`（新增，128 行）、`config/RAPHAEL.unavailable.exports`（新增，42 行）与 `board_config.h` 的 RAPHAEL 块（补丁后 `:240-257`）均来自 `kernel/patches/xnu-11215.81.4/core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch`（下文分别写作 `RAPHAEL.h(补丁后):行号`、`MASTER.arm64.raphael(补丁后):行号`、`board_config.h(补丁后):行号`）。
  - `osfmk/arm/arm_init.c`：仅 `core/0001` 改动，下文给 pin 行号并在括号注明补丁后行号（已用只读 `tm205-xnu` 树逐行核对一致）。
  - `osfmk/arm64/arm_vm_init.c`：`core/0007` 在 pin `:1893-1926` 处净增 8 行；下文引用 `arm_vm_init.c` 给 pin 行号并注明全补丁后行号。
  - 主仓只读参考树 `kernel/worktree/tm205-xnu` 存在且工作区干净，其提交栈为 pin `d4514f0` + `link/0001` + `core/0001..0006`（HEAD `6c15877`），**比当前 `main` 的 8 补丁少 `core/0007`**（`core/0007` 只改 `arm_vm_init.c` 的 physmap twig 对齐，不影响本文 `pe_fiq`/`pe_identify_machine`/`rtclock`/`sleh`/`io_map` 行号）。
- **D22AP ADT 模板结构事实**：本地只读解析 gitignored 的 D22AP 基础 ADT（路径在证据与报告中脱敏为 `<inputs>/apple/<d22ap>/base-d22ap.adt`），仅核对节点名/属性名/属性长度与硬件 `reg`/`ranges` 数值，未记录任何序列号/MAC/个人路径；逐项摘录见证据 `logs/adt-d22ap-facts.txt`。模型测试不读取该文件，也不读取任何仓外文件。

---

## 1. pinned XNU 中断/定时器真实路径

### 1.1 `gPicBase` / `gTimerBase` 映射条件与 `reg` 解析（`pexpert/arm/pe_identify_machine.c`）

`gPicBase`、`gTimerBase`、`gSocPhys` 是定义在 `pexpert/arm/pe_identify_machine.c:186-188` 的全局 `vm_offset_t`。它们只在 `pe_arm_map_interrupt_controller()`（`:190-229`）中赋值，链路如下：

1. **调用入口与时机**：`PE_init_platform(vm_initialized, args)`（`pexpert/arm/pe_init.c:412`）在 `vm_initialized == TRUE` 分支调用 `pe_arm_init_interrupts(args)`（`pe_init.c:447`；对应 `osfmk/arm/arm_init.c` pin `:634` / 补丁后 `:666` 传 `&BootCpuData`，以及 pin `:774` 的特定 quiesce 分支传 `NULL`）。`pe_arm_init_interrupts`（`pe_identify_machine.c:232-244`）先 `kprintf`，随后**仅当 `args != NULL`** 调用 `pe_arm_map_interrupt_controller()`；返回 0 则直接 `return 0`（`:237-240`），否则 `return pe_arm_init_timer(args)`（`:243`）。
2. **SoC 基址 `gSocPhys`**：`pe_arm_get_soc_base_phys()`（`:162-182`）：
   - `SecureDTFindEntry("name", "arm-io", &entryP)`（`:170`）查找 `name` 属性等于字符串 `"arm-io"` 的节点（`SecureDTFindEntry` 按属性名+字符串值查找，见 `pexpert/gen/device_tree.c:283-291` 及其 `find_entry`）；
   - 找到后读 `"device_type"`（`:172-174`）与 `"ranges"`（`:176`），执行 `gPESoCBasePhys = *(ranges_prop + 1)`（`:177`）——`ranges_prop` 类型为 `uintptr_t const *`（`:166`），在 arm64 上读取的是 `ranges` 属性**第 2 个 8 字节原生小端 `uint64_t` 字**（byte offset 8..15），不是 32-bit cell，也不是 FDT 大端 `u32`！
   - 若 `name="arm-io"` 不存在返回 0（`:181`）；`pe_arm_map_interrupt_controller` 在 `soc_phys == 0` 时直接 `return 0`（`:202-204`）。另外 `pe_identify_machine` 自身在 `pe_arm_get_soc_base_phys() == 0` 时提前 `return`（`:45-47`），此时 `gPEClockFrequencyInfo` 连默认值都不会填。
3. **`gPicBase`（PIC 查找）**：
   - 查找键：`SecureDTFindEntry("interrupt-controller", "master", &entryP)`（`:206`）——即**属性名 `interrupt-controller`、字符串值 `"master"`**，不是 `name`、`compatible` 或布尔属性！
   - `reg` 解析：读 `"reg"` 属性（`:208`），用 `*reg_prop` 和 `*(reg_prop + 1)`（`:209`）作为 `uintptr_t`（8 字节 LE）取地址和长度，映射 `gPicBase = ml_io_map(soc_phys + *reg_prop, *(reg_prop + 1))`。**映射物理地址 = `soc_phys + reg_u64[0]`，长度 = `reg_u64[1]`，是原生小端 2×u64（16 字节）元组，而不是 Linux FDT 的 4×u32 大端 cell！**
   - 若 `gPicBase == 0` 返回 0（`:212-215`）。`ml_io_map` 本身不做硬件探测（见 §1.5），映射成功只代表页表写入成功。
4. **`gTimerBase`（timer 查找）**：
   - 查找键：`SecureDTFindEntry("device_type", "timer", &entryP)`（`:217`）——属性名 `device_type`、字符串值 `"timer"`；
   - `reg` 解析与映射同 PIC：`gTimerBase = ml_io_map(soc_phys + *reg_prop, *(reg_prop + 1))`（`:220`）；`gTimerBase == 0` 返回 0（`:223-226`）；成功返回 1（`:228`）。
5. **D22AP 模板 ADT 的真实命中结果（只读本地解析实证，纠正“只有 `/arm-io/aic` 就找不到”的直觉假设）**：
   - `/arm-io` 的 `ranges` 为 48 字节（6 个 u64 LE）：`[0x0, 0x200000000, 0x100000000, 0x600000000, 0x600000000, 0x200000000]`，因此 `pe_arm_get_soc_base_phys()` 返回 `ranges_u64[1]` = **`0x200000000`**（非 0，`pe_identify_machine` 与 `pe_arm_map_interrupt_controller` 都不会在此早退）。
   - `/arm-io/aic` 具有 `interrupt-controller = "master\0"`（7 字节字符串）和 `device_type = "interrupt-controller\0"`、`reg` 32 字节（4 个 u64 LE：`[0x32100000, 0x8000, 0x32108000, 0x1000]`）。所以 `SecureDTFindEntry("interrupt-controller", "master")` **会命中 `/arm-io/aic`**，进而映射 `gPicBase` 物理地址 = `0x200000000 + 0x32100000` = **`0x232100000`**（长度 `0x8000`）——这是 Apple AIC 物理地址，**绝不是 SM8150 GICD `0x17a00000`**，也不是 GICv3 需要的 GICD/GICR 双窗口。
   - `/arm-io/aic-timebase` 具有 `device_type = "timer\0"`、`reg` 16 字节（2 个 u64 LE：`[0x32108000, 0x1000]`）。全树只有这一个节点 `device_type` 字符串值等于 `"timer"`，因此 `SecureDTFindEntry("device_type", "timer")` **会命中 `/arm-io/aic-timebase`**，映射 `gTimerBase` 物理地址 = `0x200000000 + 0x32108000` = **`0x232108000`**（长度 `0x1000`）。
   - 两个 `ml_io_map` 都会返回非零内核 VA（只写页表不访问 MMIO），于是 `pe_arm_map_interrupt_controller()` 返回 **1**（`:228`），而不是失败返回 0。但 `gPicBase`/`gTimerBase` 指向两个与 SM8150 硬件无关的地址；全 pinned XNU grep 确认 `gPicBase`/`gTimerBase` 除 `pe_identify_machine.c:186-260` 外**没有任何读取者**，而 arm64 `pe_arm_init_timer` 又传入 `empty_funcs`（见下），所以当前它们只是被保存而未被解引用。同理，`pe_init_fiq` 走的是 `SecureDTLookupEntry(NULL, "/arm-io/gic", ...)` 绝对路径查找（`pe_fiq.c:81`），与上面的属性查找是两套不同入口。

### 1.2 `pe_fiq.c`、`HAS_GIC_V3`、相关符号编译/链接事实

- **源码规模**：pinned `pexpert/arm/pe_fiq.c` 全文仅 177 行，**只定义 `pe_init_fiq` 一个 C 函数**（外加 `HAS_GIC_V3` 分支内的 `static` 变量与 `static` 辅助函数 `find_gicr_pe_base`）。全 pinned XNU 树 grep：
  - **不存在名为 `pe_fiq` 的函数**（grep `pe_fiq` 仅命中文件名 `pe_fiq.c` 与 `files.arm64` 编译条目）；
  - **不存在 `ml_get_pic_base` 或 `ml_get_timer_base`**（全树 0 命中）；`gPicBase`/`gTimerBase` 只在 `pe_identify_machine.c` 内部定义与赋值。
  - `pe_init_fiq` 声明在 `pexpert/pexpert/arm/protos.h:38`，`pe_fiq.c` 经 `pexpert/conf/files.arm64:3` 恒编译（`standard`）。
- **不定义 `HAS_GIC_V3`（本机 RAPHAEL 现状）**：`RAPHAEL.h(补丁后):45-57` 与 `board_config.h(补丁后):240-257` 均未定义 `HAS_GIC_V3`，`MakeInc.def` 的 RAPHAEL 编译宏也只有 `-DARM64_BOARD_CONFIG_RAPHAEL -mcpu=cortex-a76 -D__ARM_ARCH_8_2__=1`（`core/0001` 补丁 `MakeInc.def` hunk 说明）。`#if HAS_GIC_V3`（`pe_fiq.c:15`）对未定义标识符求值为 0，因此只编译空函数体：
  ```c
  void pe_init_fiq(void) {}   /* pe_fiq.c:173-176 */
  ```
  该分支外部符号依赖：**无**（不引用 DT、MMIO、`panic`、定时器或自旋锁符号）。反汇编层面函数仅一条 `ret`（本机 CI `kernel.macho` 内联/符号表情况见下）。

- **`pe_init_fiq` 的真实调用点（不是“没人调用”）**：
  - `PE_init_cpu()` 在 `pexpert/arm/hwtrace/hwtrace.c:469-478` 的无条件末尾调用 `pe_init_fiq()`（`:477`）；`hwtrace.c` 在 `pexpert/conf/files.arm64:9` 为 `standard` 恒编译。
  - `PE_init_cpu()` 在 `osfmk/arm/arm_init.c` 被调用两处：启动 CPU `kernel_startup`/`arm_init` 路径 pin `:657`（补丁后 `:689`，紧接着 pin `:658` / 补丁后 `:690` 调 `fiq_context_init(TRUE)`），以及从核启动路径 pin `:777`（紧接着 pin `:779` 调 `fiq_context_init(TRUE)`）。
  - 因此 `pe_init_fiq` 在时序上**正好位于开启虚拟定时器 `CNTV_CTL_EL0.ENABLE` 之前**（见 §1.3），这是最小接线可利用的现成挂点。
  - 另有一处 `arm_init.c:774` 的 `PE_init_platform(TRUE, NULL)` 只传 `NULL`，在 `pe_arm_init_interrupts` 里跳过 `pe_arm_map_interrupt_controller` 但仍调 `pe_arm_init_timer(NULL)`（`ml_init_timebase` 因 `args == NULL` 不执行，`pe_identify_machine.c:269`）。

- **定义 `HAS_GIC_V3=1` 时编译成什么、为什么“只定义宏”编译不过**：
  - 若只在 `RAPHAEL.h` 写 `#define HAS_GIC_V3 1` 而不提供 `GICR_*`/`GICD_*`/`ICC_*` 宏，**`pe_fiq.c` 直接编译失败**：它 `#include <pexpert/arm64/board_config.h>`（`pe_fiq.c:12`），而这些宏只定义在 `pexpert/pexpert/arm64/VMAPPLE.h:61-85`（已全树 grep 核实，`proc_reg.h`、`apple_arm64_common.h`、`board_config.h` 均无定义），`RAPHAEL.h` 也不包含 `VMAPPLE.h`（包含 `VMAPPLE.h` 会引入 `VMAPPLE=1`、`APPLEVIRTUALPLATFORM=1`、`CPU_HAS_APPLE_PAC=1`，违反 bare-metal 边界）。
  - 若把 `VMAPPLE.h:61-85` 的宏补齐，`pe_init_fiq` 编译出的完整行为（`pe_fiq.c:71-171`）：
    1. 静态全局 `gicd_base`/`gicr_base`/`gicr_size`（`:19-21`）与 `MACHINE_TIMEOUT` 实例 `gicr_wake_timeout_ns`（默认 `1000000000ULL` ns = 1 s，`:16-17`）；
    2. `SecureDTLookupEntry(NULL, "/arm-io/gic", &entry)`（`:81`），失败 `panic`（`:83`）；
    3. `reg` 属性长度 `< 4 * sizeof(uint64_t)`（即 `< 32` 字节）则 `panic`（`:95-97`），随后按 `uint64_t` LE 读 `[0]`=GICD 偏移、`[1]`=GICD 长度、`[2]`=GICR 偏移、`[3]`=GICR 长度（`:101-104`），映射 `ml_io_map(soc_base_phys + gicd_base_prop, ...)` 与 `ml_io_map(soc_base_phys + gicr_base_prop, ...)`（`:99,107,114`），`soc_base_phys` 仍来自 `pe_arm_get_soc_base_phys()` 的 `ranges_u64[1]`；
    4. `find_gicr_pe_base()`（`:47-68`）：用 `MPIDR_EL1 & (MPIDR_AFF1_MASK | MPIDR_AFF0_MASK)` 逐 `0x20000` 扫描 `GICR_TYPER`（64-bit 读），比较 `GICR_TYPER >> 32` 的 Aff 位，匹配到 `GICR_TYPER_LAST`（`0x10`）仍未命中则 `panic`（`:67`）；
    5. 唤醒 redistributor（清 `GICR_WAKER` 的 `PROCESSORSLEEP=0x2`，轮询 `CHILDRENASLEEP=0x4` 清零，超时用 `nanoseconds_to_deadline` + `mach_absolute_time` 判定并 `panic`，`:127-142`）；
    6. 写 `GICR_IGROUPR0 = 0x81FFFFFF`（`:145`）、`GICR_ISENABLER0 = 1 << 27`（`:148`）；
    7. 设置 `ICC_SRE_EL1.SRE`、`ICC_BPR0_EL1=0`、`ICC_PMR_EL1=0xFF`、`ICC_CTLR_EL1` 清 `ICC_CTLR_EOIMODE`（`:151-163`），最后 `GICD_CTLR |= ENABLEGRP0`（`0x1`）、`ICC_IGRPEN0_EL1 = 1`（`:166-170`）。
  - **`pe_fiq.c` 寄存器偏移是否标准 GICv3？——偏移是标准 GICv3 偏移，但驱动序列不是完整通用 GICv3 驱动**：
    - 逐宏对照 pinned Linux `include/linux/irqchip/arm-gic-v3.h` 与 `drivers/irqchip/irq-gic-v3.c`：
      - `GICD_CTLR = 0x0`（`VMAPPLE.h:67` ↔ Linux `arm-gic-v3.h:13` `0x0000`）、`GICD_CTLR_ENABLEGRP0 = 0x1`（`VMAPPLE.h:69`）标准；
      - `GICR_TYPER = 0x08`（`VMAPPLE.h:71` ↔ `arm-gic-v3.h:116` `0x0008`）、`GICR_WAKER = 0x14`（`VMAPPLE.h:72` ↔ `:118` `0x0014`）标准（RD 帧偏移）；
      - `GICR_IGROUPR0 = 0x10080`、`GICR_ISENABLER0 = 0x10100`（`VMAPPLE.h:73-74`）是 **RD 基址 + 64 KiB SGI 帧基址（`0x10000`，Linux `irq-gic-v3.c:216` `gic_data_rdist_sgi_base = rd_base + SZ_64K`）+ SGI 帧内 `0x80`/`0x100` 偏移**（`arm-gic-v3.h:22-23` 给出 `GICD_IGROUPR=0x0080`、`GICD_ISENABLER=0x0100`，`:230-231` 定义 `GICR_IGROUPR0`/`GICR_ISENABLER0` 自 SGI_base 起算）——**对 GICR 而言完全标准**，`pe_fiq.c` 是把它们加在 PE 起点 `gicr_pe_base` 上（`pe_fiq.c:43-44`），算术正确；
      - `GICR_PE_SIZE = 0x20000`（`VMAPPLE.h:63`）标准（RD 64 KiB + SGI 64 KiB）；`GICR_TYPER_LAST = 0x10`（bit 4）、`GICR_WAKER_PROCESSORSLEEP=0x2`/`CHILDRENASLEEP=0x4`（`VMAPPLE.h:77-80` ↔ `arm-gic-v3.h:148-149`）标准；
      - `ICC_SRE_SRE = 0x1`（`VMAPPLE.h:84`）标准；**`ICC_CTLR_EOIMODE = 0x1`（`VMAPPLE.h:82`）宏名与值不符标准 EOIMode 位**：标准 `ICC_CTLR_EL1.EOIMode` 在 **bit 1**（Linux `arm-gic-v3.h:548-551` `ICC_CTLR_EL1_EOImode_SHIFT = 1`，`drop` 值 `1 << 1 = 2`），`0x1` 是 bit 0（CBPR），所以 `pe_fiq.c:162` 实际清的是 CBPR 而非 EOIMode。
    - 但**配置序列只服务 Apple VMAPPLE vtimer + Group 0/FIQ 半成品路径，不能直接驱动 SM8150**：
      1. **DT 路径与基址相加错误**：硬编码 `/arm-io/gic`（`pe_fiq.c:81`）；D22AP ADT 无此节点（只有 `aic`），不注入必 `panic`（`:83`）；注入后还会把 `pe_arm_get_soc_base_phys()` 的 `0x200000000` 加到 `reg` 上（`:99,107,114`）。若 `reg` 填 SM8150 绝对 PA `0x17a00000`，实际映射 `0x217a00000`（完全偏离 GICD）；若填“相对 0 偏移”则 `/arm-io` `ranges[1]` 又不是 0。且 `reg` 要求 4×u64 LE（32 字节），不能照抄 DTS 的 8×u32 BE FDT `reg` 字节（尽管两者恰好都是 32 字节总长，字节序和单元打包完全不同）。
      2. **PPI 中断号错误**：`pe_fiq.c:148` 只开 `1 << 27`（注释写 “PPI 27”，实际 GICR_ISENABLER0 的位下标是 **INTID** 27）。SM8150 `arm,armv8-timer` 的 virtual timer 是 `<GIC_PPI 3 IRQ_TYPE_LEVEL_LOW>`（`arch/arm64/boot/dts/qcom/sm8150.dtsi:4604`），`GIC_PPI` 的 cell1 是 **0 起 PPI 编号**，INTID = `16 + 3` = **19**（换算依据 `drivers/irqchip/irq-gic-v3.c:1633-1635`），所以 SM8150 vtimer 应写 `1 << 19` 而非 `1 << 27`。
      3. **Group 组位配置与使能组不匹配 SM8150 定时器**：GICv3 `IGROUPR` 位值 1 表示 Group 1、0 表示 Group 0（pinned Linux `irq-gic-v3.c:1317-1319` 先注释 `/* Configure SGIs/PPIs as non-secure Group-1 */` 再 `writel_relaxed(~0, rbase + GICR_IGROUPR0 ...)` 为直接证据）。`pe_fiq.c:145` 写 `0x81FFFFFF` 把 INTID **25..30 的组位清 0（Group 0）**、INTID 0..24 与 31 置 1（Group 1）——这是为 Apple vtimer INTID 27 定制的（27 落在 25..30 内，故 Group 0 对 Apple 自洽）；但 SM8150 定时器 INTIDs **16,17,18,19** 的组位全为 **1（Group 1）**，而 `pe_fiq.c` 只开 Group 0（`GICD_CTLR.EnableGrp0` 与 `ICC_IGRPEN0_EL1`，`:167-169`），从未开 Group 1 NS（`GICD_CTLR.EnableGrp1NS` / `ICC_IGRPEN1_EL1`），结果 SM8150 定时器中断连投递组都没开。
      4. **致命：异常 C 处理函数不做 GICv3 ACK/EOI，非 Apple 路径会自旋或空调用**：`fleh_fiq` 汇编向量跳入 `sleh_fiq`（`osfmk/arm64/locore.s:1319-1328`）。在 `sleh_fiq`（`osfmk/arm64/sleh.c:2379-2479`）中，读 `ICC_IAR0_EL1`（`:2421`）和写 `ICC_EOIR0_EL1`（`:2468`）**都包在 `#if APPLEVIRTUALPLATFORM`（`:2420,2466`）里**！RAPHAEL 定义 `APPLEVIRTUALPLATFORM=0`，走 `:2446-2464` 通用块：不看 GIC IAR、不做 EOI，先靠 `ml_get_timer_pending()` 分类（`:2406`），随后**无条件调用 `rtclock_intr(TRUE)`**（`:2462`）。对 level-sensitive 定时器中断，不 EOI/不停 timer 时中断保持 active/pending，返回后立刻重入，形成死循环。若改走 IRQ（`sleh_irq`，`sleh.c:2347-2376`），RAPHAEL 的 `board_config.h(补丁后):240-257` 未定义 `USE_APPLEARMSMP`（其他 SoC 在 `board_config.h:42,68,...` 显式定义 1），`#if USE_APPLEARMSMP` 为假（`:2357`），直接调用 `cdp->interrupt_handler(...)`（`:2361-2364`）——在未调用 `ml_install_interrupt_handler`（`osfmk/arm64/machine_routines.c:944-964`）注册 IOKit 中断处理对象前该函数指针为 NULL，一来 IRQ 即空指针跳转；且该分支同样没有 `ICC_IAR1_EL1` ACK / `ICC_EOIR1_EL1` EOI。

- **外部符号与 `kernel.macho` / `RAPHAEL.unavailable.exports` 逐项核对**：
  - 本机只读解析了主仓 T-M1-35 的 CI 产物 `<repo>/artifacts/kernel-ci/run-52875929901/kernel.macho` 的 `LC_SYMTAB`（完整表见证据 `logs/kernel-macho-symbols.txt`）。该表共 **6497** 个符号，**只包含最终 Mach-O 导出符号**（`_arm_vm_init`、`_kernel_bootstrap`、`_pe_init_platform` 等内部符号也都不在表中，因此“不在 `LC_SYMTAB`”只代表**未导出**，不等于未编译进内核；`EXTERNAL_MODULE_OBJECTS` 静态链入内核时由 `link/0001` 直接放进链接列表（`link/0001-...patch` `MakeInc.kernel` hunk），静态链接可解析内部符号，但最终导出表不外发它们）。
  - `pe_fiq.c`（`HAS_GIC_V3=1` 分支）引用的外部符号逐项核对：

    | 符号 | 源码出处（pinned XNU） | `RAPHAEL.unavailable.exports`（`core/0001` 新增 42 行表）是否过滤 | CI `kernel.macho` `LC_SYMTAB` 是否导出 |
    | --- | --- | --- | --- |
    | `_pe_init_fiq`（本文件定义） | `pexpert/arm/pe_fiq.c:71` / `:174` | 否 | 未导出（不在 6497 项导出表内） |
    | `_pe_arm_get_soc_base_phys` | `pe_identify_machine.c:163` | 否 | 未导出（内部调用无碍；独立模块引用若只拿导出表会 undefined） |
    | `_SecureDTLookupEntry` | DT 查找（`pe_fiq.c:81` 调用） | 否 | 已导出（地址 `0xfffffe0007987bf0`） |
    | `_SecureDTGetProperty` | `pe_fiq.c:89` 调用 | 否 | 已导出（地址 `0xfffffe00079880b0`） |
    | `_ml_io_map` | `osfmk/arm64/machine_routines.c:1789-1794`，导出声明在 `config/Unsupported.exports:141` | 否 | 已导出（地址 `0xfffffe00073de380`） |
    | `_nanoseconds_to_deadline` | `osfmk/kern/clock.c:1657-1668`（内部调 `_mach_absolute_time`） | 否 | 未导出（静态链入可链接，纯 KPI 导出表链接不可用） |
    | `_mach_absolute_time` | `osfmk/arm/rtclock.c:166` 起；`config/Mach.exports:30` 导出 | 否 | 已导出（地址 `0xfffffe00073e3800`） |
    | `_panic` | 内核 `panic`（`pe_fiq.c:67,83,91,96,110,117,138`） | 否 | 已导出 |
    | `_ml_get_cpu_number` / `_ml_get_cpu_number_local` | `pe_fiq.c:67,139` `panic` 参数计算 | 否 | 均已导出（地址 `0xfffffe00073de400` / `0x...de4c0`） |
    | `os_atomic_load`（`pe_fiq.c:134`） | 宏展开为内联原子读（`libkern/os/atomic_private.h:282`） | 否（无外部符号） | 不产生外部符号（内联） |
    | `MACHINE_TIMEOUT`（`pe_fiq.c:17`） | 展开定义全局变量 `gicr_wake_timeout_ns` | 否 | 本文件内部/静态符号，非外部依赖 |
    | 系统寄存器读写 `__builtin_arm_rsr64/wsr64`、isb | `pe_fiq.c:51,151-169`（`ICC_SRE_EL1`/`ICC_BPR0_EL1`/`ICC_PMR_EL1`/`ICC_CTLR_EL1`/`ICC_IGRPEN0_EL1`） | 否 | 编译为内联 `mrs`/`msr` 指令，无外部符号 |
    | `_fleh_fiq_generic`（`pe_identify_machine.c:254` 引用但 arm64 未使用于注册） | `locore.s:1309-1315` 定义，函数体为 `PANIC_UNIMPLEMENTED`（注释明写 “placeholder which should never be invoked”） | 否 | 未导出（内部汇编符号，内核内引用可解析） |
    | `_pe_fiq`、`_ml_get_pic_base`、`_ml_get_timer_base` | pinned XNU **不存在这些符号**（全树 grep 0 定义） | 不在表内 | 不在表内（符号本身不存在） |

  - `RAPHAEL.unavailable.exports` 全部 42 行只含 `_pmap_iommu_*`、`_sart_get_desc`、`*dart_*`、`_uat_get_desc`、`IOUnifiedAddressTranslator` 相关类符号、`_pmap_has_iofilter_protected_write`、`_pmap_cs_configuration`（`core/0001` 补丁 `RAPHAEL.unavailable.exports` 段），由 `config/Makefile` 过滤 `Private.exports`/`Private.arm64.exports`（同补丁 `config/Makefile` hunk）；它**没有过滤任何 GIC、DT、timebase、timer 或 IPI 符号**，上述“未导出”是因为它们本来就属于内核内部符号、不在任何 `.exports` 文件里，而非被 `RAPHAEL.unavailable.exports` 删掉。

### 1.3 `ARM_ARCH_TIMER` 下 `pe_arm_init_timer`、`ml_init_timebase` 与 `rtclock_early_init` / `timer_call_init` 依赖

- **宏取值（本机编译宏精确结论）**：
  - `ARM_ARCH_TIMER`：**已定义（值为 1/非零宏标记）**，见 `RAPHAEL.h(补丁后):49`（`#define ARM_ARCH_TIMER`）；`HAS_APPLE_GENERIC_TIMER` **未定义**（只在 `H15.h:48`/`H16.h:48` 定义），故 `KERNEL_TIMEBASE(reg)` 展开为 `"CNTV..."` 原生通用定时器寄存器而非 `"AGT..."`（`osfmk/arm64/machine_routines.c:2331-2336`）。
  - `HAS_GIC_V3`：**未定义**，`#if HAS_GIC_V3` 为 **0**（§1.2）。
  - `HAS_CLUSTER`：**未定义**，`#if HAS_CLUSTER` 为 **0**（`RAPHAEL.h` 与 `board_config.h(补丁后):240-257` 均未定义；`board_config.h(补丁后):248-249` 注释明确说明 `ml_parse_cpu_topology()` 以 `!HAS_CLUSTER` 运行，将 P/E cluster-type 映射为 1/0）。`NO_MONITOR=1`（`RAPHAEL.h(补丁后):46`）且 `XNU_MONITOR` 未定义。
  - `MACH_ASSERT`：**0（关闭）**。`pins/xnu.toml:83` 固定 `kernel_config = "RELEASE"`，CI 构建产物为 `kernel.release.raphael`（`.github/workflows/kernel.yml:172-173`）。`MASTER.arm64.raphael(补丁后):33` `KERNEL_RELEASE = [ KERNEL_BASE ]`，而 `:32` `KERNEL_BASE` 列表不含 `mach_assert`（`:34` `KERNEL_DEV` 与 `:35` `KERNEL_DEBUG` 才含 `mach_assert`）；`config/MASTER:592-596` 说明 `<mach_assert>` 选项生成 `mach_assert.h` 控制 `MACH_ASSERT`。因此 RELEASE 下 `#if MACH_ASSERT`（如 `sleh.c:2350,2382,2371,2475`）与 `assert(...)` 运行时断言关闭。`USE_APPLEARMSMP` 对 RAPHAEL 也未定义（`#if` 求值 0）。
- **`pe_arm_init_timer` 注册的真实回调（`pe_identify_machine.c:246-273`）**：
  - 局部 `generic_funcs = {&fleh_fiq_generic, NULL, NULL}`（`:254`）和 `empty_funcs = {NULL, NULL, NULL}`（`:255`），类型 `struct tbd_ops` 三字段依次为 `tbd_fiq_handler`、`tbd_get_decrementer`、`tbd_set_decrementer`（`osfmk/arm/machine_routines.h:379-386`）。
  - `#if defined(__arm64__)` 下**无条件把 `tbd_funcs = &empty_funcs`**（`:263-264`），`eoi_addr = 0`、`eoi_value = 0`（`:252-253`）。`pic_base`/`timer_base`/`soc_phys` 在 `:259-261` 读局部变量后没有任何使用（连回调参数都没传进去）。
  - 只有 `args != NULL` 才调用 `ml_init_timebase(args, tbd_funcs, eoi_addr, eoi_value)`（`:269-271`）。
  - `ml_init_timebase`（`osfmk/arm64/machine_routines.c:990-1005`）仅在 `cpu_data_ptr == &BootCpuData` 且 `rtclock_timebase_func.tbd_fiq_handler == NULL` 时拷贝 `rtclock_timebase_func = *tbd_funcs`、写 `rtclock_timebase_addr = int_address`（0）。启动 CPU 在 `PE_init_platform(TRUE, &BootCpuData)` 传入的正是 `&BootCpuData`（`arm_init.c` pin `:634`），因此它**确实会执行拷贝**，但拷进去的是 `{NULL, NULL, NULL}` 且 `rtclock_timebase_addr = 0`。
  - **关键死路事实**：全 pinned XNU 树 grep `rtc_timebase_func`（`rtclock_timebase_func` 宏展开目标，`osfmk/arm/rtclock.h:65,82`）只有 3 处命中——结构体字段声明 `:65`、宏定义 `:82`、以及 `machine_routines.c:1001-1002` 的判空与赋值，**全树没有任何代码调用 `rtc_timebase_func.tbd_fiq_handler` 或 `tbd_get_decrementer`/`tbd_set_decrementer`**！所以在 pinned arm64 XNU 中，靠 `tbd_ops`/`ml_init_timebase` 注册定时器回调是一条**只写不读的死路**；XNU arm64 真正的 timer 中断处理写死在 `sleh_fiq` → `rtclock_intr` 路径，定时器硬件寄存器读写直接由 `ml_set_decrementer`/`ml_get_timer_pending`/`fiq_context_init` 用系统寄存器完成。
- **XNU 定时器硬件访问（不读 GIC MMIO）**：
  - `ml_set_decrementer`（`machine_routines.c:2342-2353`）：若 `cpu_data_ptr->cpu_set_decrementer_func` 非空则调它，否则写 `CNTV_TVAL_EL0`（`:2352`，`RAPHAEL` 无 `HAS_APPLE_GENERIC_TIMER` 故走原生 `CNTV_*`）。
  - `ml_get_timer_pending`（`:2491-2495`）：读 `CNTV_CTL_EL0.ISTATUS`，纯系统寄存器。
  - `fiq_context_init`（`:2584-2589`）调 `_enable_virtual_timer()`（`:2571-2581`）：写 `CNTV_CTL_EL0 = CNTV_CTL_EL0_ENABLE`（打开虚拟定时器但不显式设 `IMASK` 位，故使能后中断输出线有效）、写 `CNTP_CTL_EL0` 置 `IMASKED` 屏蔽物理定时器。**该过程完全不访问 GICD/GICR MMIO**。
  - `mach_absolute_time`（`rtclock.c:166` 起）经 `ml_get_timebase`（`machine_routines.c:2396` 起，内部 `:2404` 调 `ml_get_hwclock`）→ `ml_get_hwclock`（`:2389-2393`）→ `nonspeculative_timebase`（`:2372-2384`）用 `ISB` + 读 `CNTVCT_EL0`（`:2361-2363` 的 `speculative_timebase` 用 `KERNEL_TIMEBASE("CNTVCT_EL0")`），**纯系统寄存器读，不依赖 FIQ 初始化、不读任何未映射 MMIO**。因此 `pe_init_fiq` 在 `:134-137` 用 `mach_absolute_time` 做唤醒超时不会在 MMIO 上卡死（但它依赖 `CNTVCT_EL0` 单调计时，`CNTFRQ` 已由固件设置）。
- **`rtclock_early_init` 与 `timer_call_init` 是否 panic/自旋/空指针**：
  - 调用顺序（`osfmk/arm/arm_init.c`）：
    - pin `:382`（补丁后 `:407`）`PE_init_platform(FALSE, args)` → `pe_identify_machine`（`pe_init.c:445`）：填 `gPEClockFrequencyInfo`，`timebase_frequency_hz` 默认 `24000000`（`pe_identify_machine.c:53`），若 `/cpus` 第一个 `state="running"` 的 CPU 节点有 `timebase-frequency` 属性则按 `size == 8` 读 `uint64_t`、否则读 `uint32_t` 覆盖（`:64-81`），并令 `dec_clock_rate_hz = timebase_frequency_hz`（`:82`）。
    - pin `:566`（补丁后 `:598`）`arm_vm_init(xmaxmem, args)`。
    - pin `:482`（补丁后 `:507`）`rtclock_early_init()`；pin `:490`（补丁后 `:515`）`timer_call_init()`。
    - pin `:634`（补丁后 `:666`）`PE_init_platform(TRUE, &BootCpuData)` → `pe_arm_init_interrupts` → `pe_arm_init_timer`。
    - pin `:650`（补丁后 `:682`）`cpu_timebase_init(TRUE)`；pin `:657`（补丁后 `:689`）`PE_init_cpu()` → `pe_init_fiq()`；pin `:658`（补丁后 `:690`）`fiq_context_init(TRUE)`。
  - **`rtclock_early_init` 本身（`osfmk/arm/rtclock.c:85-103`）**：只调 `PE_register_timebase_callback(timebase_callback)`（`:87`）并设置验证标志；`PE_register_timebase_callback`（`pe_init.c:576-581`）立即调 `PE_call_timebase_callback`（`:584-594`），后者把 `gPEClockFrequencyInfo.timebase_frequency_hz` 作为 `timebase_num`、`1` 作为 `timebase_den` 传给 `timebase_callback`。
  - **`timebase_callback`（`rtclock.c:106-142`）的 panic 条件**：`timebase_den < 1 || timebase_den > 4 || timebase_num < timebase_den`（`:112-116`）则 `panic("rtclock timebase_callback: invalid constant ...")`。若 ADT `timebase-frequency` 是 19200000（`board.toml:1256` 经 `boot/adt/adtlib.py:437` 注入覆盖 D22AP 的 8 字节 0 占位；本卡只读核实 D22AP 原始 `cpu0` 该属性 8 字节值为 0），则 `num=19200000, den=1` 合法，GCD 约分（`:120-138`）纯整数运算，**不访问 MMIO、不触发 FIQ、不会因为 GIC/pe_init_fiq 为空而 panic**。（注：`pe_identify_machine.c:158-159` 若 `timebase` 为 0 存在 C 除零 UB `bus_clock_rate_hz / dec_clock_rate_hz`，AArch64 硬件 `UDIV` 除 0 返回 0 不触发异常，随后仍由 `rtclock.c:114` 的 `0/1` 检查 panic——这正是 `board.toml:1244-1245` 注释所述 `timebase=0` 在 `rtclock_early_init` panic 的根因。）
  - **`timer_call_init`（`osfmk/kern/timer_call.c:264-268`）**：调 `timer_longterm_init()` 与 `timer_call_init_abstime()`；后者（`:222` 起，如 `:227-241`）只做 `nanoseconds_to_absolutetime` 转换与阈值赋值（`nanoseconds_to_absolutetime` 依赖已算好的 timebase 比例常量），锁初始化由 `timer_longterm_init` 完成，**不碰定时器 MMIO，不因 FIQ 未初始化而空指针自旋或 panic**（前提是 timebase 非 0 且中断屏蔽状态满足锁约束）。
  - **`clock_timebase_init`（`osfmk/kern/clock.c:388-399`）**：由后续 `rtclock_init`（`rtclock.c:148-162`）调用，做 `nanoseconds_to_absolutetime` 与 `sched_timebase_init`，也不直接读 GIC MMIO。
  - **真正缺的是什么**：到 `fiq_context_init(TRUE)`（`arm_init.c` pin `:658` / 补丁后 `:690`）之后，`CNTV_TVAL_EL0` 会被 deadline 重载、`CNTV_CTL_EL0.ENABLE` 已开，**但 GICD/GICR 从未初始化/映射使能、虚拟定时器 PPI（SM8150 INTID 19）从未在 `GICR_ISENABLER0` 使能、Group/转发配置不对且 `sleh_fiq` 不做 IAR0 ACK/EOIR0 EOI**。结果：(1) 开 FIQ/IRQ 前或没有有效 PPI 路由时，`mach_absolute_time` 与纯计数器逻辑照常工作，但定时器中断不会正常进入并被确认；(2) 一旦某个错误配置的 PPI/SPI（例如误入的 Group 1 信号或 IPI）触发 IRQ，`sleh_irq` 会因 `cdp->interrupt_handler == NULL`（未注册 IOKit handler）发生**空函数指针调用**（`sleh.c:2361-2364`），或在 `sleh_fiq` 出现**无 IAR/EOI 的定时器误分发/重入**（`sleh.c:2446-2463`）。所以“能过 `rtclock_early_init`”不等于“早期定时器/异常 FIQ 已可用”。

---

## 2. SM8150 GICv3 与 arch timer 硬件事实（pinned `sm8150.dtsi` 取证）

来源：`pins/linux-reference.toml` `[mainline]` commit `adc218676eef25575469234709c2d87185ca223a` 的 `arch/arm64/boot/dts/qcom/sm8150.dtsi`。关键原文行摘录存于证据 `logs/dtsi-sm8150-excerpts.txt`。

### 2.1 GIC 控制器节点 `intc`（`arch/arm64/boot/dts/qcom/sm8150.dtsi:4362-4369`）

- 节点名/标签/单元地址：`intc: interrupt-controller@17a00000`（`:4362`）。
- `compatible = "arm,gic-v3"`（`:4363`）——确认 **GICv3**。
- `interrupt-controller;`（`:4364`）——布尔属性（FDT 中属性值长度为 0，非字符串 `"master"`！XNU 的 `SecureDTFindEntry("interrupt-controller", "master")` 查找 Apple ADT 字符串约定，不能直接把 Linux 布尔 `interrupt-controller` 原样转成空属性塞进去还指望 `pe_arm_map_interrupt_controller` 命中）。同时根节点 `/` 有 `interrupt-parent = <&intc>`（`:25`）。
- `#interrupt-cells = <3>`（`:4365`）——每个中断描述符 3 个 cell（type、number、flags；GICv3 绑定 `Documentation/devicetree/bindings/interrupt-controller/arm,gic-v3.yaml:40-48` 说明至少 3、PPI 分区可 4）。
- **cells 宽度与 `reg` 解析**：
  - `/` 根节点 `#address-cells = <2>`、`#size-cells = <2>`（`:26-27`）；
  - 直接父节点为 `soc: soc@0`（`:898`），其 `#address-cells = <2>`、`#size-cells = <2>`、`ranges = <0 0 0 0 0x10 0>`、`compatible = "simple-bus"`（`:899-903`）——`soc` 的 `ranges` 是子总线地址到父地址的**恒等映射**（偏移 0，总线窗口总长 `0x10 << 32` = 64 GiB）。
  - 因此 `intc` 的 `reg` 每个元组是 **2 个 address cells + 2 个 size cells = 4 个 32-bit 大端 cell（16 字节）**，两个元组共 8 个 cell = **32 字节**（`:4366-4367`）：
    - **GICD**：`<0x0 0x17a00000 0x0 0x10000>`（`:4366`）→ 64 位基址 `(0x0 << 32) | 0x17a00000` = **`0x17a00000`**，长度 **`0x10000` = 65536 字节（64 KiB）**，半开物理区间 **`[0x17a00000, 0x17a10000)`**。与 Linux `GIC_V3_DIST_SIZE = 0x10000`（`include/linux/irqchip/arm-gic-v3.h:104`）一致。
    - **GICR**：`<0x0 0x17a60000 0x0 0x100000>`（`:4367`）→ 64 位基址 **`0x17a60000`**，长度 **`0x100000` = 1048576 字节（1 MiB）**，半开物理区间 **`[0x17a60000, 0x17b60000)`**，行尾注释 `/* GICR * 8 */`（`:4367`）表示 8 个 redistributor。
  - **GICR 内部帧几何**：每个 redistributor 区域步长 **`0x20000`（128 KiB）**（`GICR_PE_SIZE`，VMAPPLE.h:63 也是该标准值），其中：
    - RD 控制帧 `[pe_base + 0x00000, pe_base + 0x10000)`（含 `GICR_TYPER` `pe_base+0x08` 8 字节、`GICR_WAKER` `pe_base+0x14` 4 字节）；
    - SGI/PPI 帧 `[pe_base + 0x10000, pe_base + 0x20000)`（`GICR_IGROUPR0` 在 RD 相对偏移 `0x10080`、`GICR_ISENABLER0` 在 `0x10100`、`GICR_ICENABLER0` 在 `0x10180`）。
    - 8 个 redistributor 恰好占满整个 DTS GICR 窗口：`8 × 0x20000 = 0x100000`，最后一个（index 7）`pe_base = 0x17a60000 + 7 × 0x20000 = 0x17b40000`，其结束边界 `0x17b40000 + 0x20000 = 0x17b60000` 正好等于 `GICR_BASE + GICR_SIZE`。每个 PE 的 `GICR_TYPER` 内嵌 affinity 值（GICR_TYPER bits `[63:32]` 含 Aff 字段，`GICR_TYPER >> 32` 后与 `MPIDR_EL1` 的 `AFF1|AFF0` 位比较即可按本核拓扑匹配，`pe_fiq.c:50-64` 的扫描思路是标准做法；具体 MPIDR Aff1 编码留待真机读回校验）。
  - **窗口互不重叠与相邻设备**：GICD `[0x17a00000, 0x17a10000)` 与 GICR `[0x17a60000, 0x17b60000)` 之间有 `0x50000`（320 KiB）空隙，互不重叠。MMIO 架构定时器 `timer@17c20000`（`0x17c20000` 起、大小 `0x1000` 见 `:4390`）在 GICR 之后 `0xA0000`（640 KiB）以外，也不重叠。GICD/GICR 基址均 64 KiB 对齐，同时也是 16 KiB（`0x4000`）页大小的整数倍，GICD 长度为 16 KiB 的 4 倍、GICR 为 64 倍，`ml_io_map` 按 16 KiB 页 `round_page` 后跨度精确等于 `0x10000` 和 `0x100000`，不会把相邻窗口多包进页内。
- **GIC 维护中断（GIC 自身 PPI）**：`interrupts = <GIC_PPI 9 IRQ_TYPE_LEVEL_HIGH>`（`:4368`）→ cell0 `GIC_PPI = 1`（`include/dt-bindings/interrupt-controller/arm-gic.h:14`）、cell1 `9`、cell2 `4`（`IRQ_TYPE_LEVEL_HIGH` 见 `include/dt-bindings/interrupt-controller/irq.h:17`），解码 INTID = `16 + 9` = **25**。这是 GIC maintenance interrupt，不是 arch timer 中断。

### 2.2 架构定时器节点与 PPI 中断列表

`sm8150.dtsi` 中有**两个不同的 timer 节点**，必须严格区分：

1. **`timer` 节点（系统 ARM 架构定时器，`arch/arm64/boot/dts/qcom/sm8150.dtsi:4600-4606`，位于根节点下）**：
   - `compatible = "arm,armv8-timer"`（`:4601`）——ARMv8 系统 generic timer（使用 `CNTV_*`/`CNTP_*` 系统寄存器，即 `ARM_ARCH_TIMER` 路径）；
   - **没有 `reg` 属性**（纯系统寄存器 timer），**也没有 `timebase-frequency` 或 `clock-frequency` 属性**（全文件 grep `timebase-frequency` 为 0 命中）；
   - `interrupts`（`:4602-4605`）四个 3-cell 描述符（`<GIC_PPI n IRQ_TYPE_LEVEL_LOW>`，`IRQ_TYPE_LEVEL_LOW = 8` 见 `irq.h:18`）按 pinned 绑定 `Documentation/devicetree/bindings/timer/arm,arch_timer.yaml:38-41` 与枚举 `include/clocksource/arm_arch_timer.h:32-35` 的顺序排列：

     | 数组下标 | 绑定语义（`arm,arch_timer.yaml:38-41`） | DTS 原文行号与值 | cell0 类型 | cell1（PPI 编号） | cell2 flags | INTID = `16 + cell1` | GICR 使能位掩码 |
     | --- | --- | --- | --- | --- | --- | --- | --- |
     | 0 | secure physical timer (`sec-phys`) | `:4602` `<GIC_PPI 1 IRQ_TYPE_LEVEL_LOW>` | 1 (`GIC_PPI`) | 1 | 8 (`IRQ_TYPE_LEVEL_LOW`) | **17** (`0x11`) | `1 << 17` (`0x20000`) |
     | 1 | non-secure physical timer (`phys`) | `:4603` `<GIC_PPI 2 IRQ_TYPE_LEVEL_LOW>` | 1 (`GIC_PPI`) | 2 | 8 (`IRQ_TYPE_LEVEL_LOW`) | **18** (`0x12`) | `1 << 18` (`0x40000`) |
     | 2 | virtual timer (`virt`，XNU 默认使用) | `:4604` `<GIC_PPI 3 IRQ_TYPE_LEVEL_LOW>` | 1 (`GIC_PPI`) | 3 | 8 (`IRQ_TYPE_LEVEL_LOW`) | **19** (`0x13`) | `1 << 19` (`0x80000`) |
     | 3 | hypervisor timer (`hyp-phys`) | `:4605` `<GIC_PPI 0 IRQ_TYPE_LEVEL_LOW>` | 1 (`GIC_PPI`) | 0 | 8 (`IRQ_TYPE_LEVEL_LOW`) | **16** (`0x10`) | `1 << 16` (`0x10000`) |

   - **极重要的高通非标 PPI 事实**：ARM 架构参考/绑定示例（`arm,arch_timer.yaml:121-124` 示例写 `<1 13 ...>, <1 14 ...>, <1 11 ...>, <1 10 ...>`）常用 INTIDs 29/30/27/26，**但 SM8150 的 Qualcomm DTS 明确改成 cell1 = 1/2/3/0，对应 INTIDs 17/18/19/16**！XNU 在 `RAPHAEL`（无 `HAS_APPLE_GENERIC_TIMER`）下使用 **`CNTV_TVAL_EL0`/`CNTV_CTL_EL0`/`CNTVCT_EL0` 虚拟定时器**（`machine_routines.c:2352,2493,2575`），对应 **virtual timer PPI，INTID 19（PPI cell1 = 3）**。若凭 Apple 经验或 `pe_fiq.c:147-148` 去使能 INTID 27，开的是另一个无关 PPI。
   - **cell0 type 与 INTID 基数规则**：`GIC_SPI = 0`、`GIC_PPI = 1`（`include/dt-bindings/interrupt-controller/arm-gic.h:13-14`）。Linux `irq-gic-v3.c:1626-1635`：要求 `param_count >= 3`（否则 `-EINVAL`），type `0` → `INTID = param[1] + 32`，type `1` → `INTID = param[1] + 16`；sense 取 `param[2] & IRQ_TYPE_SENSE_MASK`（`irq-gic-v3.c:1656`，掩码 `0x0f` 见 `include/linux/irq.h:85`）。GICv3 绑定规定 SPI cell1 范围 `[0-987]`（INTIDs 32..1019）、PPI cell1 范围 `[0-15]`（INTIDs 16..31），其余值属于保留/越界（`arm,gic-v3.yaml:51-53`；1023 为 spurious `VMAPPLE.h:61`）。INTIDs 0..15 是 SGI（`SGI_NR = 16`，`irq-gic-v3.c:91`），INTIDs 0..31 合起来共用 `GICR_ISENABLER0`/`GICR_IGROUPR0` 的单个 32-bit bank（所以 INTID 0..31 的 bank 下标恒为 0，不能加 `bank_index * 4` 写 SGI 帧 bank 1 的保留偏移）。SPI INTIDs ≥ 32 则写 **GICD** 的 `GICD_ISENABLER + 4*(intid//32)`（`arm-gic-v3.h:23`；Linux 位运算 `1 << (intid % 32)`、字偏移 `(intid/32)*4` 见 `irq-gic.c:181-183`）。

2. **`timer@17c20000` 节点（内存映射定时器帧，`arch/arm64/boot/dts/qcom/sm8150.dtsi:4385-4399`）**：
   - `compatible = "arm,armv7-timer-mem"`（`:4389`），这是给 SoC 内存映射定时器帧用的（非 CPU 系统寄存器 CNTV 路径）；其自身 `reg = <0x0 0x17c20000 0x0 0x1000>`（`:4390`，沿用父总线 2/2 cells）基址 `0x17c20000`、长度 `0x1000`；
   - 声明 **`clock-frequency = <19200000>`（`:4391`）**——即 19.2 MHz 系统计数频率；子 `frame@17c21000` 有 `frame-number = <0>`、`interrupts = <GIC_SPI 8 ...>, <GIC_SPI 6 ...>`（`:4393-4398`）及内部 `#address-cells=<1>`/`#size-cells=<1>`（`:4386-4387`），不要与 PPI timer 混为一谈。
   - **timebase 核对**：DTS 的 `arm,armv8-timer` 节点本身无 `timebase-frequency`（按 `arm,arch_timer.yaml:60-64`，固件已通过 `CNTFRQ_EL0` 统一配置频率，不应依赖 DT 属性）。`19200000` Hz 与已注入 ADT 的 timebase 完全一致：`boards/raphael/board.toml:1256` 已有 `timebase_frequency_hz = 19200000`，来源在 `board.toml:1267`（指向 pinned mainline `arch/arm64/boot/dts/qcom/sm8150.dtsi:4385-4391` 的 `clock-frequency`），注入代码在 `boot/adt/adtlib.py:437`（把 ADT `/cpus/*/timebase-frequency` 从模板占位 0 改为 `board.toml` 值并校验 `:473-479`）。

### 2.3 `board.toml` 已有/缺失记录核对（本卡不改 `board.toml`）

| 硬件事实 | 是否在 `boards/raphael/board.toml` 已有来源 | 现状与后续建议 |
| --- | --- | --- |
| `timebase_frequency_hz = 19200000` | **已有来源**：值在 `board.toml:1256`（`[cpu]`），来源在 `:1267`（指向 `arch/arm64/boot/dts/qcom/sm8150.dtsi:4385-4391`） | 直接沿用，无需重复键 |
| 单个外设 SPI 号（如 `irq_gic_spi = 133`、`i2c_irq_gic_spi = 584`） | **已有记录**：`board.toml:831`（来源 `:853` → `sm8150.dtsi:3657`）与 `board.toml:297`（来源 `:341` → `sm8150.dtsi:1637`） | 注意这两个键存的是 **DTS SPI cell1 编号**（SPI index），写 GICD 时必须加 `32` 转成 INTID（133→165，584→616），不是 GICR PPI INTID |
| GICD 基址 `0x17a00000`、大小 `0x10000` | **未记录**（全 `board.toml` grep 无 `17a00000` 或 GIC 基址键） | 可后续在 `board.toml` 新增 `[interrupt]`（或 `[platform.gic]`）段，按本仓来源字段规则登记 pinned mainline DTS 来源（对应纯文本路径 `arch/arm64/boot/dts/qcom/sm8150.dtsi:4366`） |
| GICR 基址 `0x17a60000`、大小 `0x100000`、8 个 redistributor / stride `0x20000` | **未记录** | 同上，来源化到 `arch/arm64/boot/dts/qcom/sm8150.dtsi:4367`；stride 引用 GICv3 规范/`arm-gic-v3.h` |
| GIC `compatible = "arm,gic-v3"`、`#interrupt-cells = 3`、维护 PPI `GIC_PPI 9` (INTID 25) | **未记录** | 来源 `arch/arm64/boot/dts/qcom/sm8150.dtsi:4363,4365,4368` |
| Arch timer 4 个 PPI（cell1 `1/2/3/0`，INTIDs `17/18/19/16`，flags `8`）及 virtual timer PPI = `INTID 19` | **未记录** | 来源 `arch/arm64/boot/dts/qcom/sm8150.dtsi:4600-4605`；后续 `board.toml` 若登记，建议存 INTID 与 cell1 两套命名清晰的键并各自写来源行，避免 `irq_gic_spi` 那样的编号歧义 |

---

## 3. 最小接线方案对比与推荐单一机制（提案文本，不落盘代码）

### 3.1 路径 (a)：注入 `/arm-io/gic` ADT 节点 + 定义 `HAS_GIC_V3=1` 复用 `pe_fiq.c`

**寄存器偏移结论先行**：`pe_fiq.c` 用的 GICD/GICR 寄存器偏移（除 `ICC_CTLR_EOIMODE` 宏值 `0x1` 实际是 CBPR 位而非 bit1 EOIMode 外）**是标准 GICv3 偏移**（含 `0x10080`/`0x10100` 的 SGI 帧内寻址与 `0x20000` 的 PE 步长），不是 Apple 私有 MMIO 魔改偏移。

**但即使偏移标准，直接走 (a) 在 SM8150 上不可行，理由全部来自 pinned 源码**：

1. **宏与编译阻断**：只定义 `HAS_GIC_V3=1` 会因 `VMAPPLE.h:61-85` 的宏缺失而编译失败；在 `RAPHAEL.h` 补齐这些宏已经属于改 XNU 源码适配层，不再是“只注入 ADT”。
2. **ADT 节点/属性硬约束与基址偏移错配**：
   - `pe_fiq.c:81` 硬编码绝对路径 `/arm-io/gic`，D22AP ADT 只有 `/arm-io/aic`（`name="aic"`、`interrupt-controller="master"`），不注入新节点必在 `:83` `panic`；注入 `/arm-io/gic` 属于伪造 XNU 查找树（且名字 `gic` 倒不算伪装 AIC，但属性格式必须按 Apple 私有 ADT 规则特制）。
   - `reg` 必须是 ≥32 字节且按 **4 个原生小端 u64** 读（`:95-104`），顺序为 `(gicd_off, gicd_size, gicr_off, gicr_size)`；Linux DTS 的 `reg` 是 8 个大端 u32 cell，两者不能互换。
   - 映射地址为 `soc_base_phys + reg_u64[i]`（`:107,114`），而 `soc_base_phys` 被 `pe_arm_get_soc_base_phys()` 固定为 `/arm-io` `ranges` 第 2 个 u64 = D22AP 模板的 **`0x200000000`**（`pe_identify_machine.c:177`）。若 `/arm-io` `ranges` 不改，`reg` 里填 `0x17a00000` 会映射到 `0x217a00000`；要凑出 `0x17a00000` 就得填下溢值 `0x17a00000 - 0x200000000`（64 位回绕负偏移）或改掉 `/arm-io` `ranges`（而 `/arm-io` `ranges` 又影响串口等其它使用 `pe_arm_get_soc_base_phys` 的代码，如 `pe_serial.c:408,463,718,834`）。这迫使修改 ADT 总线属性，违反最小侵入。
3. **配置内容对 SM8150 是错的**：如 §1.2 逐项证明，`GICR_IGROUPR0=0x81FFFFFF` 把 SM8150 定时器 INTIDs 16..19 全留在 Group 1（而只开 Group 0），`GICR_ISENABLER0=1<<27` 开的是 Apple vtimer INTID 27 而不是 SM8150 的 INTID 19，`ICC_IGRPEN1_EL1`/`EnableGrp1NS` 完全没开。
4. **XNU 异常处理链本身缺 GICv3 ACK/EOI**：`sleh_fiq` 只在 `APPLEVIRTUALPLATFORM` 下读写 `ICC_IAR0_EL1`/`ICC_EOIR0_EL1`（`sleh.c:2420-2422,2466-2471`），非 Apple 分支无条件调 `rtclock_intr(TRUE)`（`:2462`）且不 EOI——level-sensitive timer FIQ 一进就死循环重入。因此 (a) 最终**必然还要改 `pe_fiq.c`（改基址来源、PPI、Group）并改 `sleh.c`（加 IAR/EOI 和正确路由）**，所谓“复用原 `pe_fiq.c` 不改代码”的优势完全不存在；既改了这两处，留下它那套硬编码 Apple PPI 的框架只会增加耦合。

结论：**否决路径 (a)**。同时否决“伪装 Apple AIC 节点让 `gPicBase` 工作”和“给 `pe_init_fiq`/`sleh` 挂空桩”：前者没有 GICv3 硬件语义（且实测 `pe_arm_map_interrupt_controller` 已经把 Apple `0x232100000` 当 PIC 映射了，只是没人读），后者违反 AGENTS「不挂空桩、无多余开关」硬规则。

### 3.2 路径 (b)：独立最小 GICv3 + arch timer PPI 驱动与极薄 XNU 胶水（推荐）

**核心判断**：在 pinned XNU arm64 上，`tbd_ops`/`ml_init_timebase` 回调无人调用（死路）、`sleh_fiq`/`sleh_irq` 缺 GIC IAR/EOI、`pe_init_fiq` 在正确时机（`arm_init.c` pin `:657` / 补丁后 `:689`，位于 `cpu_timebase_init` 之后、`fiq_context_init` 开 `CNTV` 之前）已被 `PE_init_cpu()` 调用。因此最小机制是：**保留 XNU 已有的 `ARM_ARCH_TIMER` 系统寄存器定时器实现（`CNTV_*`/`CNTVCT`）与 `rtclock_intr` 核心逻辑不动，只在外部模块实现一个自足的最小 GICv3 Group 0 PPI 驱动，并在 XNU 树内只加 extern 调用胶水接通“初始化挂点”和“FIQ ACK/EOI 挂点”**。

#### 3.2.1 单一中断路由策略（一条路径、无 boot-arg 开关）

- **中断组与向量**：选用 **Group 0 → FIQ → `fleh_fiq` → `sleh_fiq`** 作为 arch timer 的唯一投递通道，理由：
  - XNU arm64 原生 timer handler 就是 `sleh_fiq`（里面已有完整的 `rtclock_intr(TRUE)` 调用与 preemption 记账，`sleh.c:2379-2479`），`fleh_fiq` 向量已由 `locore.s` 安装（`locore.s:1319-1328`），无需改异常向量表；
  - `sleh_irq` 的通用非 Apple 分支依赖 `cdp->interrupt_handler`（`sleh.c:2361`）和 `ICC_IAR1`/`EOIR1`，接入它需要额外实现 IOKit nub/source 模型或 AppleSMP 接口，超出早期定时器最小闭环；
  - **为了避免意外 SPI/Group1 中断触发空指针 `sleh_irq`**：本最小方案在 GICD/GICR 初始化时**只使能 timer 那一个 PPI（`INTID 19`）**，不使能任何 SPI（`GICD_ISENABLER` 不开任何位）、不使能其它 PPI/SGI，也不发 SGI IPI（SGI/IPI 属于后续 `T-M1-PRE-05` 从核 bring-up 任务范围，届时需另立 SPI/IPI 分发方案）；因此早期没有任何 IRQ 被路由到 CPU，不会误入 `sleh_irq` 空指针分支。同时保持 CPU CPSR 的 IRQ/FIQ 屏蔽位由 XNU 原有 `spl`/启动流程管理（`fiq_context_init` 注释明确 “Interrupts still disabled”，`machine_routines.c:2586`）。
- **Group 0 电平与 ACK/EOI 语义**：
  - arch timer virtual PPI 是电平敏感（DTS `IRQ_TYPE_LEVEL_LOW`，`sm8150.dtsi:4604`；GIC 对 arch timer PPI 的标准配置为 level-sensitive、写 ICFGR 对应位为 0 = level）。PPI 电平反相（nCNTVIRQ 低有效）由 GIC PPI 输入端硬件约定处理，DTS 写 `IRQ_TYPE_LEVEL_LOW` 即可佐证。
  - `ICC_SRE_EL1.SRE=1`、`ICC_BPR0_EL1=0`、`ICC_PMR_EL1=0xFF`（值来源 `pe_fiq.c:157-158`，优先级掩码全放行）；本方案**不改 `IPRIORITYR`**，沿用 PPI 硬件优先级复位值（避免引入无来源优先级常量），只通过 `GICR_ISENABLER0` 使能唯一 timer PPI。
  - `ICC_CTLR_EL1`：保持 `EOIMode=0`（即 EOI 同时完成 priority drop + deactivate，写 `ICC_EOIR0_EL1` 一次即可，不需要分两次写 `ICC_EOIR0` + `ICC_DIR`），可用 `ICC_CTLR_EL1` 读回确认 bit1 为 0（bit1 定义见 `arm-gic-v3.h:548-551`）。因此实现中**不要用 VMAPPLE 的 `ICC_CTLR_EOIMODE=0x1` 宏去清位**。
- **定时器 PPI 选择**：**virtual timer PPI `INTID 19`**（`sm8150.dtsi:4604` `<GIC_PPI 3 IRQ_TYPE_LEVEL_LOW>`，INTID = 16+3），与 XNU 现有的 `CNTV_TVAL_EL0`/`CNTV_CTL_EL0` 操作严格一一对应（`machine_routines.c:2352,2493,2575`）。不启用 `sec-phys`（17）、`phys`（18）、`hyp`（16），避免与 ATF 保留的 secure phys timer 冲突。

#### 3.2.2 模块归属与边界（不跨写别人寄存器、manifest 依赖无环）

- **业务驱动所有者：`platform` 子系统，落在现有模块 `soc/sm8150/platform`**（目录 `drivers/soc/sm8150/platform/`，`kernel/subsystems/platform/manifest.toml` 的 `modules` 已含 `"soc/sm8150/platform"`，无需新建并行 module 目录）：
  - 新增源文件建议：`src/sm8150_gicv3.c`（MMIO/GICR 扫描/唤醒/Group0/ISENABLER0/IAR/EOI）+ 纯逻辑头/源（地址与 INTID/帧选择可放 `sm8150_gicv3_route.h` 纯内联或单独 portable 文件）与对应 `tests/` 主机测试；命名用 `sm8150_gicv3_*`（AGENTS §5 SM8150 公共模块命名）。
  - **只写 GICD（`0x17a00000`..）与当前 PE 对应的 GICR 窗口（`0x17a60000` 起每 0x20000 步长）**，绝不写 Apple AIC 地址、不碰 `/arm-io/aic`、不改 `gPicBase`/`gTimerBase` 语义。
  - **不依赖 `cpu` 模块**：`kernel/subsystems/cpu/manifest.toml` 里 `cpu` 已 `depends = ["platform"]`，为保持子系统 manifest 依赖图无环，`platform` 的 GICv3 驱动自己读 `MPIDR_EL1`（`AFF1|AFF0` 掩码取自 pinned `proc_reg.h` 宏）扫 `GICR_TYPER` 找本核 redistributor，不调用 `cpu` 模块函数。
  - 硬件地址/INTID 来源：后续实施任务将 §2.3 表中“未记录”项先来源化进 `board.toml`（来源指向 pinned DTS 行号），由生成/板级配置传入 `platform` GIC 初始化接口；本最小阶段禁止把 GIC 地址藏进无来源硬编码而不在 `board.toml` 登记（AGENTS 规则 4）。`timebase_frequency_hz` 直接读现有 `board.toml:1256`。
- **XNU 树内极薄胶水所有者：`core-kernel`**（`kernel/subsystems/core-kernel/manifest.toml` 职责即 XNU 通用适配与外部模块 hook）：
  - 树内只加 **extern 函数声明与直接调用**（通过既有 `EXTERNAL_MODULE_OBJECTS` 机制由 `link/0001` 链入内核，`.github/workflows/kernel.yml:157` 已传入对象列表）：
    1. `pexpert/arm/pe_fiq.c`：在 `#if defined(RAPHAEL)`（`RAPHAEL.h` 已 `#define RAPHAEL 1`，`RAPHAEL.h(补丁后):45`）分支让 `pe_init_fiq(void)` 调用外部函数 `sm8150_gicv3_fiq_init(void)`（返回值非 0 时调 `panic`）；`#else` 保持 pinned 原有行为不变（不污染 VMAPPLE/其它配置）。
    2. `osfmk/arm64/sleh.c` `sleh_fiq`：在 `#if defined(RAPHAEL)` 分支（放在函数开头 prologue 之后，替代原“猜类型 + 无条件 `rtclock_intr`”块）调用外部 `int sm8150_gicv3_fiq_ack_and_eoi(void)`：
       - 返回 `1`（本次 IAR0 取到的 INTID 正是配置的 timer PPI 19，且外部函数已完成写 `ICC_EOIR0_EL1` + `isb`）：树内执行原有 `cdp->cpu_decrementer = -1; rtclock_intr(TRUE);` 片段（复用 `sleh.c:2452-2463` 现有逻辑，不复制 timer 业务代码）；
       - 返回 `0`（spurious `GIC_SPURIOUS_IRQ = 1023`，未写 EOI，符合规范）：树内直接走 `sleh_interrupt_handler_epilogue()` 与返回，不调 `rtclock_intr`；
       - 返回负值（意外 Group 0 INTID，外部函数已做必要清理/EOI）：树内 `panic` 暴露异常路由（不静默吞错、不空转）。
       - 非 RAPHAEL 分支完全保持原 pinned 代码。外部模块只依赖内核导出的 **`ml_io_map`**（`Unsupported.exports:141` 且在 `kernel.macho` 导出表中）或树内 wrapper 传入的已映射 VA，**外部模块不反向引用未导出的 `rtclock_intr`/`pe_init_fiq`/`ml_init_timebase`/`nanoseconds_to_deadline`**，从接口设计上消除未导出符号链接隐患。
  - `core-kernel` 树内胶水改动补丁后续作为新的最小通用 hook 补丁系列导出（如 `core/0008-...` 或独立 area，具体编号由实施任务按 `tools/xnu-tree export` 顺序定，本卡不命名死文件序号以免与并发任务冲突）。

#### 3.2.3 精确调用顺序、MMIO 映射 API 与 `invalid_ttep`/TTBR0 关系

- **MMIO 映射在 `arm_vm_init` 前为什么不能用 `ml_io_map`**：
  - `ml_io_map(phys, size)`（`osfmk/arm64/machine_routines.c:1788-1794`）调 `io_map(phys, size, VM_WIMG_IO, VM_PROT_DEFAULT, false)`（`osfmk/arm/io_map.c:88-133`）。
  - 当 `startup_phase < STARTUP_SUB_KMEM`（`io_map.c:101`）时，`io_map` 取 `start = virtual_space_start`（`:105`），累加 `round_page(size)`（`:106`），调用 `pmap_map_bd`（`:114`）写页表。而 `virtual_space_start` 全局变量是在 `pmap_bootstrap()` 里才赋值的（`osfmk/arm/pmap/pmap.c:2356`），`pmap_bootstrap` 又在 **`arm_vm_init` 内部末尾**才被调用（`osfmk/arm64/arm_vm_init.c` pin `:2283` / 全补丁后 `:2291`）；同时 `kernel_pmap` 的 L1 根页 `cpu_tte` 在 `arm_vm_init` 中分配（`arm_vm_init.c:1989-1990`），`pmap_map_bd_with_options` 用 `pmap_pte(kernel_pmap, vaddr)` 查表，查不到直接 `panic("pmap_map_bd")`（`pmap.c:1960-1963`）。
  - 因此**在 `arm_vm_init` 之前绝不能调 `ml_io_map`**（`virtual_space_start` 尚未初始化、`kernel_pmap` 表未建好，轻则返回 0 地址附近 VA，重则 panic）。
  - 启动早期 bootstrap 阶段（`start.s` 建立的 TTBR0 V=P identity map）只覆盖内核段窗口（见 `core/0001` 注释与 `pins/xnu.toml:159-160` 的 `start.s:560-583,613-619` 引用），GIC PA `0x17a00000`/`0x17a60000` 不在内核物理段内。本方案**不需要在 `arm_vm_init` 之前做任何 GIC MMIO**：`rtclock_early_init` 和 `mach_absolute_time` 只用 `CNTVCT_EL0` 系统寄存器即可正常工作（§1.3 已证）。
- **`arm_vm_init` 之后与 `invalid_ttep` 切换的影响**：
  - `arm_vm_init` 先调 `set_mmu_ttb_alternate(cpu_ttep & TTBR_BADDR_MASK)` 把 `cpu_ttep` 写进 **TTBR1_EL1**（`arm_vm_init.c` pin `:2180`；`set_mmu_ttb_alternate` 写 `TTBR1_EL1` 见 `osfmk/arm64/machine_routines_asm.s:271-279`），随后 `set_mmu_ttb(invalid_ttep & TTBR_BADDR_MASK)` 写进 **TTBR0_EL1**（`arm_vm_init.c` pin `:2184` / 全补丁后 `:2192`；`set_mmu_ttb` 写 `TTBR0_EL1` 见 `machine_routines_asm.s:291-299`）。
  - 所以 TTBR0 `invalid_ttep` 是 **EL0 用户态地址空间表**，不是内核 MMIO 映射表；`ml_io_map` 经 `pmap_map_bd` 建立的内核 VA 映射位于 **TTBR1 的 `kernel_pmap`** 中，在 `invalid_ttep` 切换之后照常有效。
  - 在 `arm_init` pin `:634` / 补丁后 `:666`（`PE_init_platform(TRUE, ...)`）之后、`STARTUP_SUB_KMEM` 之前（`startup.h:64-67` 枚举顺序 `KPRINTF` 在 `KMEM` 前，`arm_init` pin `:580` 只初始化到 `STARTUP_SUB_KPRINTF`），`startup_phase < STARTUP_SUB_KMEM` 成立，`ml_io_map` 走 `virtual_space_start` + `pmap_map_bd` 早期分支（`io_map.c:101-115`）并写入 `VM_WIMG_IO` 对应的非缓存 `CACHE_ATTRINDX_DISABLE` 属性（`pmap.c:1928-1944`），不产生 IOKit/kmem 依赖（`pins/xnu.toml:178-182` 的 stage display 结论同样验证了此点）。
- **最终调用顺序提案（严格先后，禁止颠倒）**：

  1. `arm_vm_init` 完成、`kernel_startup_initialize_upto(STARTUP_SUB_KPRINTF)` 完成（MMIO 映射可用前提满足）。当前 retry-10 卡点若仍在 `arm_vm_init` 窗口内，**本方案完全尚未执行**，因为挂点在 `arm_init.c` pin `:657`（`PE_init_cpu()` → `pe_init_fiq()`）。
  2. `arm_init` 调 `cpu_timebase_init(TRUE)`（pin `:650` / 补丁后 `:682`）与 `PE_init_cpu()`（pin `:657` / 补丁后 `:689`）→ 调用 `pe_init_fiq()`（RAPHAEL 分支 extern 调外部模块 `sm8150_gicv3_fiq_init()`）。外部模块内部顺序：
     - a. 读回 DTS/board.toml 来源的 GICD/GICR PA 与大小并做合法性断言（非 0、不重叠、大小匹配 `0x10000`/`0x100000` 或 GICR 为 `0x20000` 整数倍）；
     - b. `ml_io_map(gicd_pa, gicd_size)` 和 `ml_io_map(gicr_pa, gicr_size)` 各映射一次（本模块私有 VA，不碰 `gPicBase`/`gTimerBase`）；可选读 `GICD_PIDR2`（偏移 `0xFFE8`，`arm-gic-v3.h:45`）确认 `ARCH` 字段（bits 7:4 掩码 `0xF0` 等于 `0x30` = GICv3，掩码/值见 `arm-gic-v3.h:100-101`），不符立即失败返回错误码，由树内 `panic` 停机（不继续写错误硬件）；
     - c. 扫 `GICR_TYPER` 找本核 `MPIDR_EL1 & (AFF1|AFF0)` 对应的 redistributor（找不到返回错误码），唤醒 `GICR_WAKER`（清 bit1 `ProcessorSleep`、轮询 bit2 `ChildrenAsleep` 清 0，超时判据用 `CNTVCT_EL0` 计数差值 + `CNTFRQ_EL0` 换算成 1 s，直接读系统计数器避免依赖 `nanoseconds_to_deadline` 未导出符号）；
     - d. 在本地 SGI 帧写 `GICR_ICENABLER0`（RD 相对偏移 `0x10180`，即 SGI 帧内 `0x180`，来源 `arm-gic-v3.h:24,232`）先把全部 banked 中断 disable（写 `0xFFFFFFFF` 屏蔽）→ 清 target PPI 的 pending（`GICR_ICPENDR0` RD 相对偏移 `0x10280`，即 SGI 帧内 `0x280`，来源 `arm-gic-v3.h:26` `GICD_ICPENDR = 0x0280` 与 SGI base = RD + `0x10000`）→ 确保 `GICR_IGROUPR0` 中 INTID 19 对应组位为 **0（Group 0）**（用读改写 `igroupr &= ~(1 << 19)`，不整体覆盖其它位）→ 写 `GICR_ISENABLER0` **仅** `1 << 19`（`0x80000`），并读回确认；
     - e. GICD 全局：确认/设置 `GICD_CTLR` 的 `EnableGrp0`（bit0，读改写 `|= 1`；不开 `EnableGrp1NS`）；
     - f. CPU interface：`ICC_SRE_EL1 |= SRE` + `isb`；`ICC_BPR0_EL1 = 0`；`ICC_PMR_EL1 = 0xFF`；确认 `ICC_CTLR_EL1` `EOIMode=0`（bit1=0）；`ICC_IGRPEN0_EL1 = 1` + `isb`。
     - g. **本核 Group0 FIQ 投递前提自检（真机安全门）**：本方案外部模块接口预留 `group0_fiq_delivery_ok` 前置条件——在 ADT/启动环境尚未确认 `SCR_EL3.FIQ`（EL3 是否把 NS Group 0 FIQ 路由到 EL1 而非 trap 到 EL3）与本机 NS 模式下 Group 0 以 FIQ 信号投递前，**初始化失败或拒绝写 `GICR_ISENABLER0` 使能位**（见下面遗留项的验证方法）；只有前提确认后才使能 PPI 19 并返回 0。模型测试已把“前提不满足 → 返回 disabled 且 `isenabler_value == 0`”固化为安全不变量。
  3. 紧接着 XNU 原流程调 `fiq_context_init(TRUE)`（`arm_init.c` pin `:658` / 补丁后 `:690` → `machine_routines.c:2584-2589` → `_enable_virtual_timer` 写 `CNTV_CTL_EL0.ENABLE`）打开虚拟定时器。此后 PPI 19 电平到达 GICR、以 Group 0/FIQ 信号投递到 EL1 时：CPU 向量进 `fleh_fiq` → `sleh_fiq`（RAPHAEL 分支调 `sm8150_gicv3_fiq_ack_and_eoi`：读 `ICC_IAR0_EL1` 取 INTID → 非 spurious 则写 `ICC_EOIR0_EL1` + `isb` → 返回 1）→ 树内调 `rtclock_intr(TRUE)` 重排 deadline → `sleh_interrupt_handler_epilogue()`。由于 EOI 已在调 `rtclock_intr` 前完成，且 `CNTV_TVAL_EL0` 由 `rtclock_intr` 重新装载新的未来 deadline，原 level 条件解除、不会中断风暴。

#### 3.2.4 与当前 `arm_vm_init` 单变量定位的关系（互不干扰）

- 当前 `T-M1-16` 的卡点窗口在 `arm_init` 入口蓝标到外部 bringup 首标 `XNU_CLOCK_RPMH` 之间（`docs/tasks/M1/T-M1-16.md:30` 明确列出 `PE_init_platform(FALSE)`、`arm_vm_init` 等候选），定位纪律是单变量定位 `arm_vm_init`（含 `T-M1-PRE-02` physmap 对齐问题）。
- 本提案的启用点**严格位于 `arm_vm_init` 返回之后**（`arm_init.c` pin `:657` `PE_init_cpu`），不修改 `start.s` bootstrap 映射、不修改 `arm_vm_init`/`pmap` 页表几何、不修改 `PE_init_platform(FALSE)` 与 `pe_identify_machine`，也不依赖当前失败前不可用的任何新 hook。
- 后续实施任务应作为**独立 RAM-only 单变量任务**排期：先在当前未通过 `arm_vm_init` 的基线上不启用本 hook 重测 `arm_vm_init`；只有 `arm_vm_init` 基线通过后，再单独合入本 GICv3+timer hook 验证定时器中断闭环，绝不把本改动混进 `arm_vm_init` 定位变量中。同样不在本卡改 `board.toml`/`adtlib.py` 或注入 `/arm-io/gic`。

---

## 4. 双实现模型测试固化点（`tests/test_gic_timer_route_model.py`）

- **双实现独立性**：
  - 闭式模型：O(1) 模运算/移位/地址加减（如 `gicr_base + rdist_index * 0x20000 + 0x10000 + reg_offset`、`(pa & (page_size-1))` 页对齐向上取整、`16 + cell1`/`32 + cell1`、位掩码 `1 << intid`）。
  - 参考模型：逐页步进枚举并检查相邻性的物理跨度计算（`mmio_span_reference`）、显式构造每个 4B/8B 寄存器槽的 `(start_pa, end_pa, width, tag)` 区间表做精确区间匹配（`_build_reference_gic_slots`/`_reference_find_slot`，拒绝 `TYPER` 内部 `+4` 子偏移与 SGI bank1 假偏移）、逐字节 `base-256` 累加解析 FDT 大端 cell、字典表查 INTID、显式状态机门序列跑启用提案（`plan_gic_timer_route_reference`），以及 ADT 原生 LE `u64` 逐字节移位解析。
- **覆盖的边界矩阵**：GICD/GICR 基址与 16 KiB/4 KiB 页边界 `±4`（及 `-1`/`+1`/`+3`）、GICR 步长与 redistributor index `-1/0/1/7/8`、部分映射 GICR 窗口、PPI cell1 `0..15`（INTIDs 16..31）与越界 `16/31/-1`、banked INTIDs `0..31`（SGI 0..15 + PPI 16..31）与 `32` 越界、SPI 边界 `0/987/988`（INTID 32/1019 边界与 spurious 1023）、保留/扩展 type cell0（`2/3/4/-1`）、`len(cells) < 3` 与 4-cell 描述符、`GICR_TYPER` 64-bit 访问 8 字节对齐（`0x09`/`0x0C` 拒绝）、跨帧与帧末 ±4 区间包含/重叠。
- **核心结论断言**：GICD/GICR 帧互不重叠且落在 DTS `reg` 内、8×`0x20000` = `0x100000`、PPI `GIC_PPI` 编码映射到 INTID 17/18/19/16 且 virtual timer 为 INTID 19、stock `pe_fiq.c` 的 `1<<27` 与 `0x81FFFFFF` 在 SM8150 上既不开 PPI 19 又把 16..19 留在 Group 1、D22AP `gPicBase` 被映射到 `0x232100000` 而非 GICD、`pe_fiq` 在 D22AP `soc_phys=0x200000000` 下加绝对 PA 得到 `0x217a00000`、启用提案在前提全满足时给出 `isenabler_pa = gicr_pe_base + 0x10100`/`value = 1<<19`，任一前提（非 GICv3、AIC、窗口重叠/超界、`pmap` 未就绪、affinity/wake 失败、timebase=0、非 PPI 或非电平、无 ACK/EOI hook、Group0 FIQ 投递未验证）不满足时一律 `enabled=False` 且使能值为 0。
- **4 个变异负例（全部用 `assertNotEqual`/`assertRaises` 抓逻辑差异，无语法错误冒充）**：
  1. `test_mutation_1_ppi_plus32_spi_offset`：PPI cell1 误用 `+32`（固定输入 `(GIC_PPI, 3, 8)` → 35 vs 19，另测 `0→32 vs 16`、`15→47 vs 31`）；
  2. `test_mutation_2_gicr_missing_page_index_and_wrong_sgi_frame`：(b1) GICR PE 基址漏加 `page_index * page_size`（固定 `rdist_index=3`，并断言 `rdist_index=0` 不受影响作对照）；(b2) SGI 帧偏移误用 `0x1000` 代替 `0x10000`（固定算得 `0x1100` vs 正确 `0x10100`，参考模型抛 `ValueError`）；
  3. `test_mutation_3_gicr_window_length_uses_gicd_length`：映射/覆盖窗口长度把 GICR 写成 GICD 长度 `0x10000`（固定 `rdist_index=1`，正确模型覆盖完整 PE 而变异模型 `covers_pe=False`），并验证双模型在相同错误输入下仍一致；
  4. `test_mutation_4_planner_hardcodes_apple_ppi27_enable_mask`：启用计划硬编码 Apple `INTID 27`/`1<<27` 替代 SM8150 `INTID 19`（固定输入 SM8150 virtual PPI cells，断言变异计划与参考计划不同且不含 `1<<19`）。

---

## 5. 未测项与后续实施 Open Items

1. **本卡纯主机取证**：未落任何代码/补丁/`board.toml`/ADT 改动，未运行 `tools/xnu-tree sync/export/verify`，未触手机、未做真机验证（L0/L1 主机模型层）。报告中所有硬件地址/PPI/频率均来自 pinned Linux DTS/pinned XNU/D22AP 模板结构只读取证，真机 GIC 实际寄存器读回值尚未验证。
2. **EL/路由寄存器前置条件（高优先真机核查）**：进入 XNU 时的 `CurrentEL`（EL1 还是 EL2；`booting.rst` 允许 EL2/EL1 非安全启动，`pins/xnu.toml:161-162`）与 EL3/ATF 的 `SCR_EL3.FIQ` 路由设置未在本机取证。若 NS Group 0 的 FIQ 信号被路由到 EL3 而非 NS EL1，FIQ 向量不会到达 `fleh_fiq`；实施任务必须先设计只读验证（在进入 `pe_init_fiq` 启用 PPI 前读 `CurrentEL`、`ICC_CTLR_EL1`、`SCTLR_EL1` 及 GICD/GICR 读回，并在 RAM-only 冒烟中以有界观察验证一次 timer FIQ 到达或判定前提失败停机），不得盲开 `CNTV` 后死等。`CPSR` FIQ mask 位何时由 XNU `spl`/startup 放开也需在同一任务中按 pinned `startup.c`/`spl` 代码路径核对（本报告已确认 `fiq_context_init` 自身断言中断仍关，`machine_routines.c:2586-2587`）。
3. **MPIDR Aff 编码与 GICR_TYPER 实际值**：SM8150 Kryo 485（4×A76 + 4×A55）各核 `MPIDR_EL1` Aff1/Aff0 编码与 GICR 0..7 的 `GICR_TYPER` affinity 字段匹配关系需真机读回确认（扫描代码按 `GICR_TYPER_LAST` 边界保护，找不到即报错 panic，绝不猜 stride 索引硬配 CPU 号）。
4. **后续 GIC SPI / SGI IPI 接线不在本最小方案内**：USB（`board.toml:831` SPI index 133 → INTID 165）、touch I2C（`board.toml:297` SPI index 584 → INTID 616）等 SPI 需要 GICD `IROUTER`/`ISENABLER`/`IGROUPR` 与 `sleh_irq`/`ml_install_interrupt_handler` 或统一 SPI dispatch 路径（含 Group1 NS 使能与 IAR1/EOIR1）；多核 IPI SGI 也依赖本 GIC 初始化完成后另立最小 IPI 分发（服务 `T-M1-PRE-05`）。这些明确留给后续单变量任务，不在 timer PPI 驱动里预埋半成品开关。
