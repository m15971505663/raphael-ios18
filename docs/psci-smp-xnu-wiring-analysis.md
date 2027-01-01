# T-M1-PRE-05 — PSCI 8 核启动与 XNU SMP 入口衔接主机取证及最小接线方案

- **任务**：`T-M1-PRE-05`（纯主机只读取证 + 双实现互验模型测试；本卡不改任何既有代码/补丁/配置/任务状态）。
- **XNU 基线**：`pins/xnu.toml:19` 固定 `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`（`xnu-11215.81.4`）。
- **只读方式**：仅用 `git --git-dir=<xnu-cache> show/grep <pin>` 读取主仓 bare 对象库；未 checkout/fetch/gc，未运行 `tools/xnu-tree sync/export/verify`，未读私有 ADT 文件、未触机。
- **行号约定**：
  - 上游文件行号均指上述 pinned commit；`config/MASTER.arm64.raphael`、`pexpert/pexpert/arm64/RAPHAEL.h`、`pexpert/pexpert/arm64/board_config.h` 为本仓 `core/0001` 新建文件，行号按补丁应用后文件计（对应 `kernel/patches/xnu-11215.81.4/core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch`）。
  - `core/0001` 只改了 `osfmk/arm64/start.s` 的 `_start` 冷启动前导玫瑰屏标记（上游 `229-232` 区域插入 25 行；应用后 `b EXT(start_first_cpu)` 在 `start.s:257`），**未改 `reset_vector`/`start_cpu`/`common_start` 任何逻辑**。下文对 `start.s` 偏移处同时给出 `上游行号(应用后行号)`。
  - `osfmk/arm/arm_init.c` 被 `core/0001` 修改后偏移：203 行处 hunk `+14`、376 行处 hunk `+11`、552 行处 hunk `+7`、706 行处 hunk `+11`。关键调用点应用后行号已在文中标注（如 `ml_parse_cpu_topology` 上游 `449` / 应用后 `474`，`raphael_kernel_bringup` 应用后 `715`）。
  - Linux 参考树 pin 见 `pins/linux-reference.toml`（`sm8150_cpu.h:11` 记为 commit `adc218676eef25575469234709c2d87185ca223a`）；下文 DTS 引用写纯文本 `path:line`。

---

## 0. 一页结论摘要

1. **当前 RAPHAEL 编译的不是 `AppleARMSMP` 路径**：`USE_APPLEARMSMP` 只在 `board_config.h` 各 Apple SoC 块定义（上游 `42,68,129,154,178,208,231,249`），RAPHAEL 块（`board_config.h:240-257` 应用后）和 `RAPHAEL.h:45-59` 均未定义它，`HAS_CLUSTER` 同样未定义。因此 `iokit/Kernel/arm/AppleARMSMP.cpp` 整体被 `#if USE_APPLEARMSMP`（`:53`）编译为空，而 `iokit/Kernel/IOCPU.cpp` 的 `#if !USE_APPLEARMSMP` 分支（`:68-237`）被编译（`iokit/conf/files.arm64:7`、`iokit/conf/files:85`，`iokitcpp` 在 `MASTER.arm64.raphael:61` 应用后 `IOKIT_BASE` 中）。
2. **非 `AppleARMSMP` 分支不能启动 SM8150 从核，且直接调用会踩内存**：
   - `cpu_start`（`osfmk/arm64/cpu.c:876-949`，由 `osfmk/conf/files.arm64:45` 编译；该 pin 无 `osfmk/arm/cpu.c`）在第 `946` 行调 `PE_cpu_start_internal(cpu_data_ptr->cpu_id, NULL, NULL)`——`target` 是**整数逻辑 CPU id**，`start_paddr`/`arg_paddr` 都是 `NULL(0)`。
   - `IOCPU.cpp:101-107` 的 `PE_cpu_start_internal` 把整数 `target` 强转成 `IOCPU *` 后调虚函数 `startCPU`（第 `104-106` 行）。`IOCPU` 是抽象类（`iokit/IOKit/IOCPU.h:58` `OSDeclareAbstractStructors`，`:84-88` 纯虚 `initCPU/quiesceCPU/startCPU`），且全 pinned 源码树内**没有任何具体 `IOCPU` 子类**（Apple 的实体在闭源 kext/KDK）。对 `target=1` 调虚函数即读地址 `0x1` 的 vtable，立即 data abort。
   - 当前配置下也没有任何东西给从核做 `ml_processor_register`：唯一 arm64 调用点在 `AppleARMSMP.cpp:201`（被宏裁掉）；非 `USE_APPLEARMSMP` 的 `IOCPUInitialize`（`IOCPU.cpp:70-86`，由 `IOStartIOKit.cpp:96` 调用）只创建锁和空数组，不创建线程也不注册 CPU。
   - `PE_cpu_start` 符号在源码树无 C 函数体，只有 `pexpert/pexpert/pexpert.h:398-401` 声明（且包在 `#if !XNU_KERNEL_PRIVATE` 内）与 `config/IOKit.exports:117` 的 `_PE_cpu_start:_PE_cpu_start_from_kext` 别名（`config/generate_linker_aliases.sh:13` 生成 `<别名> <目标>` 链接别名），落到 `IOCPU.cpp:93-98` 的 `panic("PE_cpu_start_from_kext unimplemented")`。`config/RAPHAEL.unavailable.exports`（`core/0001` 新增 42 行，patch `321-362`）不含 `PE_cpu_start*` 或 `start_cpu`。
3. **ADT `reg` 字节序与 MPIDR 核对结论（明确结论：C 侧与 PSCI 无需换字节序，错误在 `start.s` 的 AFF0 掩码）**：
   - 当前 ADT `cpu1` 的 `reg` 4 字节为 `00 01 00 00`，由 `boot/adt/adtlib.py:307-310` 用 `struct.pack("<I", 0x100)` 写入（`adtlib.py:439` 调用，输入来自 `board.toml:1282` `mpidr = "0x100"` 经 `adtlib.py:339-348` 解析）。
   - XNU `ml_readprop`（`osfmk/arm64/machine_routines.c:1018-1023`）用 `*((uint32_t const *)prop)` **主机原生小端**读取，得到 `0x00000100 = 0x100`，赋给 `cpu->phys_id`（`:1190`）。
   - SM8150 的核编号在 **MPIDR AFF1（bits 15:8）**，AFF0（bits 7:0）为 `0`：`mpidr = 0x000, 0x100, ..., 0x700`（`boards/raphael/board.toml:1273,1282,1291,1300,1309,1318,1327,1336`；Linux DTS `reg` 来源 `arch/arm64/boot/dts/qcom/sm8150.dtsi:51-78,80-102,...` 及 `sm8150_cpu.h:13`；字段掩码 `osfmk/arm64/proc_reg.h:949-954`）。`00 01 00 00` **不是**大端 `0x00010000`，也不是 AFF0=1。
   - `ml_get_cpu_number`（`machine_routines.c:1383-1394`）先把入参掩码为 `MPIDR_AFF1_MASK | MPIDR_AFF0_MASK = 0xFFFF`（`:1385`），再线性匹配 `cpus[i].phys_id`（`:1388`）。因此 `ml_get_cpu_number(0x100) == 1`，读 `MPIDR_EL1` 的本机查询 `ml_get_cpu_number_local`（`:1410-1422`）在 cpu1 硬件 `MPIDR_EL1=0x100` 时也返回 `1`（上限位如 bit31 会被 `0xFFFF` 掩掉）。
   - PSCI `CPU_ON` 的 `target_cpu` 本仓传的就是 `entry->mpidr`（`drivers/soc/sm8150/cpu/src/sm8150_cpu.c:305`），即 `0x100`（AFF1=1、AFF0=0）——**不是逻辑索引 `1`，不是 `0x01`，也不是 `bswap32(0x100)=0x00010000`**。
   - 但汇编 `reset_vector`（`start.s:145-158`）在 `HAS_CLUSTER` 未定义时走 `:149` `and x0, x15, #0xFF`（只取 AFF0），8 颗核全得 `0`，去和 `cpu_phys_id`（`machine_routines.c:1628` 由 `phys_id` 赋值为 `0, 0x100, ...`）比较：只要 slot 0 已注册，所有从核都会**错配到 slot 0（cpu0 的 `cpu_data`）**；若 slot 0 为空，则匹配失败自旋于 `b .`（`:162`、`:205`）。**因此不能直接用 `reset_vector` 作 PSCI 入口而不改掩码/字段。**
4. **最小接线核心结论（一句话）**：在 `kernel_map` 就绪之后经 XNU 原生 `ml_processor_register` → `processor_boot` → `cpu_start` 链路进入 RAPHAEL 专用的 `PE_cpu_start_internal` 适配，对每核调用 `sm8150_cpu_start_core(index, entry_pa, cpu_data_pa)`，其中 `entry_pa` 是一个**无栈 naked 二级跳板**的物理地址（用 `ml_static_vtop`/`kvtophys` 换算，4 字节对齐），跳板用 PSCI 投递在 `x0` 的 `context_id`（= 该核 `cpu_data` 物理地址）设 `x21=x0`、以 V=P `adrp/add` 设 `x20=const_boot_args` 物理地址后跳 XNU 导出的 `_start_cpu`，并同步补齐不把整数 `cpu_id` 当 `IOCPU*` 的 `PE_cpu_machine_init`/`PE_cpu_signal` 适配与 GICv3 SGI IPI 路径（B5），不放在早期 `arm_init` bringup hook 里直接 `CPU_ON`。

---

## 1. XNU arm64 secondary 入口契约（`osfmk/arm64/start.s`）

### 1.1 真实标签、导出符号与三种进入路径

`start.s` 中相关真实符号/标签（注意 `EXT(x)` 在 Mach-O 下加前导下划线生成全局符号 `_x`，不带 `EXT` 的局部标签 `start_cpu` 是不导出的小写本地符号）：

| 符号/标签 | pinned `start.s` 行（应用后行号） | 性质与作用 |
| --- | --- | --- |
| `LowResetVectorBase` | `103-113`（同） | `.globl`、`.align 12`（4 KiB）；复位向量槽 `b EXT(reset_vector)` |
| `reset_vector`（`LEXT(reset_vector)`） | `126-205`（同） | `.global`；Apple 暖复位/Monitor 恢复入口，先按 MPIDR 查 `CpuDataEntries` |
| `_start`（`LEXT(_start)`） | `230-232`（`230-231`、`:257`） | `.globl`；内核 Mach-O 链接入口（`core/0001` 恢复 `-Wl,-e,__start`），`core/0001` 在此画玫瑰屏后 `b EXT(start_first_cpu)` |
| `resume_idle_cpu`（`LEXT(resume_idle_cpu)`） | `292-296`（`317-321`） | `.globl`；设 `lr = arm_init_idle_cpu`（`adrp/add`）后 `b start_cpu`（本地 `start_cpu`） |
| `_start_cpu`（`LEXT(start_cpu)`） | `299-303`（`324-328`） | `.globl`、`start.s:298` `.align 2`（4 字节对齐）；设 `lr = arm_init_cpu` 后 `b start_cpu` |
| 局部标签 `start_cpu:` | `306`（`331`） | 无 `LEXT`，本地汇编标签；紧跟 `_start_cpu` 的 3 条指令之后，代码同一位置落入 |

PSCI `CPU_ON` 是冷启动等价物：从核从物理地址 `entry_point` 开始取指，MMU/缓存初始关闭（入口物理地址语义见 `sm8150_cpu.h:28` 引用的 `arch/arm64/kernel/psci.c:39-45`）。**PSCI 只保证把 `context_id` 放到入口 `x0`**（ARM PSCI DEN0022 `CPU_ON` 契约；SMC 侧 `context_id` 在 `x3`，投递到从核 `x0`）；它不会替调用者设置 `x20`/`x21`。

### 1.2 冷启动 `start_first_cpu` 与 `start_cpu` 寄存器约定对照

- **`start_first_cpu`（`LEXT(start_first_cpu)`，上游 `465-466` / 应用后 `490-491`）**：
  - 入口参数 `x0` = `boot_args` 物理地址（注释 `:460-463` `x0 - Boot args`）；`:472` `mov x20, x0`（`x20` = `boot_args` PA），`:473` `mov x21, #0`（`x21 = 0` 表示冷启动/非暖复位分支）。`:469-470` 解锁 OSLAR、关中断（`DAIFSet`）。
  - 关 MMU 前 PC 在物理 V=P，故 `:476-477` `adrp/add LowExceptionVectorBase` 得到物理向量基址写 `VBAR_EL1`（`:478`）。
  - `:482-486` 从 `[x20, BA_VIRT_BASE/PHYS_BASE/MEM_SIZE/BOOT_FLAGS]` 读 `x22(virtBase)`、`x23(physBase)`、`x24(memSize)`、`x26`（偏移由 `genassym.c:349-350` `offsetof(struct boot_args, virtBase/physBase)` 生成），`:485` `x25 = adrp/add bootstrap_pagetables`（物理页表根 PA）。
  - `:495-507` 用 `excepstack_top` 计算 KVA 并设 `SPSel #1` 的 `sp`（`SP_EL1`）；`:510-515` 用 `intstack_top` 设 `SP_EL0`（中断栈）；`:518-521` 用 `adrp/add arm_init` + `add lr, x22; sub lr, x23` 得到 `lr` = `arm_init` 的 KVA。
  - `:533-542` 清 bootstrap 页表；`:560-583` 定位 `_mh_execute_header` 并调整 `x22/x23/x24` 扣除内核头前内存；`:591-619` 建 V=P 与 KVA 两组 L1/L2 bootstrap 块映射（`bootstrap_pagetables` 是持久全局数组 `uint8_t bootstrap_pagetables[BOOTSTRAP_TABLE_SIZE]`，`osfmk/arm64/arm_vm_init.c:86`）；`:625` `b common_start`。在 `common_start` 中因 `x21 == 0` 跳过 `cpu_ttep` 替换（`cbz x21` `:718`），在 `:795-797` 计算 `x0 = x20 + x22 - x23`（`boot_args` KVA）后于 `:813` `ret` 进入 `lr`（`arm_init`）。

- **局部 `start_cpu:`（上游 `306-357` / 应用后 `331-382`）——从核暖启动入口逐行契约**：
  - **前置寄存器契约（注释明确写在 `:315-316` / 应用后 `340-341`）**：`x20` = `BootArgs phys address`（物理地址），`x21` = `cpu data phys address`（`cpu_data_t` 物理地址）。**入口不读 `x0` 取参数**：`x0` 在 `:327` 就被覆盖，也没有把 `context_id` 装进 `x21` 的逻辑；`lr` 在进入局部 `start_cpu` 前由 `_start_cpu`（或 `resume_idle_cpu`）的 `adrp/add` 设为 `arm_init_cpu`（物理地址，因 PC 当前按 V=P 物理执行）。`x19/x22..x26` 由函数内装载或覆盖，无需调用者预置。
  - `start.s` 行号（括号为应用后行号）逐步流程：
    1. `:319-323`（`344-348`）：`ldr x22, [x20, BA_VIRT_BASE]`、`x23 = physBase`、`x24 = memSize`；`:322` `adrp/add x25, bootstrap_pagetables`（物理 PA，后续作页表根）；`:323` `ldr x26, [x20, BA_BOOT_FLAGS]`。**若 `x20` 不是合法 `boot_args` PA，第一条 load 即异常。**
    2. `:327-328`（`352-353`）：`ldr x0, [x21, CPU_TPIDR_EL0]; msr TPIDR_EL0, x0`。`CPU_TPIDR_EL0` 偏移来自 `genassym.c:321`（`offsetof(cpu_data_t, cpu_tpidr_el0)`），该字段由 `ml_processor_register` 在 `machine_routines.c:1643-1644` 编码（`cpu_number` + `cpu_cluster_id`）。`:331`（`356`）`TPIDRRO_EL0 = 0`。
    3. `:335`（`360`）`ldr x0, [x21, CPU_EXCEPSTACK_TOP]`（偏移 `genassym.c:309`，值来自 `cpu_data_t.excepstack_top`）；`:344`（`369`）`msr SPSel, #1`；`:346`（`371`）`mov sp, x0` 设 `SP_EL1`（KVA 栈顶）。
    4. `:349`（`374`）`ldr x0, [x21, CPU_INTSTACK_TOP]`（偏移 `genassym.c:304`）；`:350-351`（`375-376`）`msr SPSel, #0` 后 `mov sp, x0` 设 `SP_EL0`（中断栈 KVA，与 `common_start` 注释 `:639` 一致）。
       - 这些 `intstack_top`/`excepstack_top` 是 KVA（由 `cpu_stack_alloc` 分配，`osfmk/arm64/cpu.c:757-766`），而此处 MMU 尚未开；**直到 MMU 开启前没有任何压栈访存**（`common_start` 调用的 `set_mmu_ttb` 是无栈叶函数，`machine_routines_asm.s:291-300`）。
    5. `:354-355`（`379-380`）：`add lr, lr, x22; sub lr, lr, x23` —— 把 `lr`（物理 VA=V=P 下的 `arm_init_cpu` 地址）转为 KVA；`:357`（`382`）`b common_start`。
    6. `common_start`（`:643-813` / 应用后 `668-838`）：
       - `:652-655`（`677-680`）从 `sysreg_restore` 装载 `TCR_EL1`；`:666-669`（`691-694`）把 `x25`（`bootstrap_pagetables` PA）交 `set_mmu_ttb` 写 `TTBR0_EL1`（`machine_routines_asm.s:298` `msr TTBR0_EL1, x0`）；`:670-672`（`695-697`）把 `bootstrap_pagetables + PGBYTES` 写 `TTBR1_EL1`。
       - `:675-700`（`700-725`）写 `MAIR_EL1`；`:701-711`（`726-736`）`tlbi vmalle1`、`dsb ish`、`ic iallu`（RAPHAEL 未定义 `__ARM_IC_NOALIAS_ICACHE__`，`RAPHAEL.h:21-23` 注释也说明刻意不声明它，故执行 icache 失效）。
       - `:718-723`（`743-748`）：**`x21 != 0` 分支**——`adrp/add/ldr x0, cpu_ttep` 把 `TTBR1_EL1` 换成 `cpu_ttep`（注释 `:713-715` 说明 `cpu_ttep` 必须已经填好）。`cpu_ttep` 是单个全局物理页表地址变量（`osfmk/arm/pmap/pmap.h:504` `extern pmap_paddr_t cpu_ttep`），在 `arm_vm_init.c:1991` `cpu_ttep = kvtophys((vm_offset_t)cpu_tte)` 赋值，并在 `osfmk/arm/pmap/pmap.c:2257` `kernel_pmap->ttep = cpu_ttep` 中作为内核 pmap 页表根。
       - `:735-740`（`760-765`）`VBAR_EL1 = ExceptionVectorsBase` 的 KVA（`__ARM_KERNEL_PROTECT__` 在 RAPHAEL 未定义，走 `ExceptionVectorsBase`）；`:747-749`（`772-774`）`MOV64 x0, SCTLR_EL1_DEFAULT; msr SCTLR_EL1` **开启 MMU 和缓存**；`:751-755` 回读比对失败则死循环；`:765-766` 开 NEON（`CPACR_EL1`）；`:770`（`795`）清 `TPIDR_EL1`（真正的 `TPIDR_EL1` 稍后由 C 上下文切换/`machine_set_current_thread` 等再设；`start_cpu` 阶段只用 `TPIDR_EL0` 传缓存 cpu 信息）。`RAPHAEL` 无 PAC（`MakeInc.def` `MACHINE_FLAGS_ARM64_RAPHAEL` `-fno-ptrauth-*`，patch `408`），`:742` `HAS_APPLE_PAC` 为 0。
       - `:793`（`818`）`cbnz x21, Ltrampoline`：因 `x21` 为 `cpu_data` PA 非 0，走暖启动 trampoline，**不走 `:795-813` 的 `arm_init` 冷启动返回**。
    7. `Ltrampoline`（`:815-823` / 应用后 `840-848`）：计算 `arm_init_tramp` 的 KVA（`adrp/add` + `x22 - x23`）并 `br x0` —— 此刻 `TTBR1_EL1` 已是 `cpu_ttep`（内核 pmap），从 V=P bootstrap 映射跳进内核 KVA 映射。
    8. `arm_init_tramp`（`:831-871` / 应用后 `856-896`）：`:865`（`890`）`mov x0, x21`，`:866`（`891`）`bl phystokv` 把 `cpu_data` PA 转为 physmap KVA（`phystokv` 定义在 `arm_vm_init.c:379-392`，按 `ptov_table` 或 `pa - gPhysBase + gVirtBase` 换算），`:871`（`896`）`ret` 到 `lr`（KVA 的 `arm_init_cpu`），参数 `x0 = cpu_data_ptr`（`arm_init_cpu` 签名为 `(cpu_data_t *cpu_data_ptr, uint64_t hib_header_phys)`，`osfmk/arm/arm_init.c:687-690` / 应用后 `:730-733`）。
  - **MMU 开启前后地址性质总结**：PSCI `entry_point` 必须是**物理地址**（MMU 关、V=P 执行）；`_start_cpu` 自身代码地址也按物理 V=P 取指，但 `_start_cpu` 只通过 `adrp/add` 构造 PC 相对地址并用 `b` 跳转，不写死绝对 KVA。`x20`/`x21` 必须是**物理地址**（`x21` 最终在 `arm_init_tramp` 里才 `phystokv` 转 KVA，但 `SP_EL1`/`SP_EL0` 在 MMU 开之前就装入了 KVA 值——开启 MMU 后 `br` 到 KVA 时 `TTBR1` 已是 `cpu_ttep`，栈 KVA 立即可用）。

### 1.3 `reset_vector` 路径与 SM8150 MPIDR 匹配（为什么不能裸跳 `reset_vector`）

- `reset_vector`（`start.s:127-205`，未被 `core/0001` 修改，行号不变）：
  - `:130-131` `OSLAR_EL1=0`、`DAIFSet` 关中断；`:135-137` `VBAR_EL1 = LowExceptionVectorBase`；`:145` `mrs x15, MPIDR_EL1`。
  - `:146-150`：`#if HAS_CLUSTER` 则 `and x0, x15, #0xFFFF`（`:147`），`#else` 则 `and x0, x15, #0xFF`（`:149`）。RAPHAEL 未定义 `HAS_CLUSTER`，故用 **0xFF 掩码**。
  - `:151-163`：`x1 = [x19 + CPU_DATA_ENTRIES]`（`x19 = ResetHandlerData`，`CPU_DATA_ENTRIES` 偏移见 `genassym.c:338`；该指针在 `cpu.c:1201` 设为 `ml_static_vtop(&CpuDataEntries)`），`x3 = x1 + MAX_CPUS*16`（`MAX_CPUS=8` 见 `board_config.h:254`，每项 16 字节、步长 `#16` 在 `:152,160`）。每项布局 `struct cpu_data_entry { void *cpu_data_paddr; cpu_data_t *cpu_data_vaddr; }`（`osfmk/arm/cpu_data_internal.h:72-74`），故 `CPU_DATA_PADDR` 在偏移 0（`genassym.c:340`）。
  - `:154-158`：`x21 = [x1, CPU_DATA_PADDR]`（空项 `cbz` 跳过），`w2 = [x21, CPU_PHYS_ID]`（偏移 `genassym.c:320`，即 `cpu_data_t.cpu_phys_id`），`cmp x0, x2; b.eq Lfound_cpu_data_entry`。
  - `:174-175` 设 `x20 = adrp/add const_boot_args`（V=P 物理地址）；`:176` 从 `x21` 取 `CPU_RESET_HANDLER`（`cpu_reset_handler` 偏移 `genassym.c:319`）；`:177` 若为 0 跳 `Lskip_cpu_reset_handler`；`:180-187` 白名单校验只允许 `resume_idle_cpu` 或 `start_cpu`（`_start_cpu`）两个地址，否则也落入跳过；`:203` `blr x0` 调它（注意 `blr x0` 会把 `lr` 改成当前 PC 返回地址，但 `_start_cpu` 会重设 `lr`）。不匹配或处理函数为空/返回时停在 `:162` 或 `:205` 的 `b .` 自旋。
- **在 SM8150 上的两重失配（源码实证）**：
  1. **掩码失配**：`cpu_phys_id` 由 `ml_processor_register` 在 `machine_routines.c:1628` 赋为 `in_processor_info->phys_id`（即 ADT `reg` 的 `0x0, 0x100, ..., 0x700`）。`MPIDR & 0xFF` 对全部 8 核都是 `0`，与 `cpu1` 的 `cpu_phys_id=0x100` 不等；反而与 slot 0（cpu0，`cpu_phys_id=0`）相等，导致所有从核共用 cpu0 的 `cpu_data` 和栈。
  2. **`cpu_reset_handler` 冷启动为 0**：`start_cpu_paddr`（全局变量，`osfmk/arm64/cpu.c:90`）在整棵树里**唯一赋值点是 `cpu.c:1228`**，位于 `ml_arm_sleep()`（函数起始 `:1000-1002`）内部的 `from_boot` 分支——`ml_arm_sleep` 是 S2R 睡眠路径，冷启动不执行。`cpu_start` 在 `cpu.c:894` 把 `cpu_reset_handler = start_cpu_paddr`（冷启动为 `NULL(0)`），`reset_vector` 在 `start.s:177` 见 0 即跳 `b .` 自旋。即便绕过 `reset_vector`，`cpu.c:894` 写入的 `cpu_reset_handler` 也不是冷启动可用的入口（后续若某路径按 `cpu_reset_handler` 恢复也会受影响）。

### 1.4 从核进入 C 后在哪里等待、何时触发 IPI

pinned 树里**没有**名为 `cpus_started` 或 `cpu_lrank` 的全局变量（全树 grep 无命中）。从核在 `start_cpu`/`common_start` 汇编阶段不自旋等待；进入 C 后的流程与同步点是：

1. `arm_init_cpu`（`osfmk/arm/arm_init.c:687-824`，应用后 `730-867`）：
   - `:691-693` 开 PAN（RAPHAEL `__ARM_PAN_AVAILABLE__=1`）；`:697-698` 调 `configure_timer_apple_regs`/`configure_misc_apple_regs(false)` —— 两者在 `osfmk/arm/machine_routines_apple.c`（由 `files.arm64` `optional nos_arm_asm` 编入 RAPHAEL）分别为空函数（`:155-157`）和空桩（`:58-62`），不碰 Apple 私有寄存器。
   - `:706` 清 `SleepState`；`:709` `machine_set_current_thread(cpu_data_ptr->cpu_active_thread)`；`:741-743` `wfe_timeout_init`/`pmap_clear_user_ttb`/`flush_mmu_tlb`；`:748` `cpu_init()`；`:758` `cpu_timebase_init(FALSE)`；`:777` `PE_init_cpu()`；`:779` `fiq_context_init(TRUE)`。
   - `:796`（应用后 `839`）`kprintf("arm_cpu_init(): cpu %d online\n", ...)`（受 `processor_should_kprintf` 限制，`:784`）；`:823`（应用后 `866`）调 `secondary_cpu_main(NULL)`，进入 `osfmk/kern/startup.c:864-872` 的 `load_context(processor->idle_thread)`（`startup.c:925+`）。首个线程由 `cpu_start` 在 `cpu.c:900-906` 设为 `startup_thread`（若有）否则 `idle_thread`。
2. **真正的启动握手/等待机制（基于 `processor_instartup` 事件与 `cpu_signal`）**：
   - `cpu_data_init` 把 `cpu_data_ptr->cpu_signal` 初始化为 `SIGPdisabled`（`osfmk/arm64/cpu.c:800`）。
   - 首个线程 `processor_start_thread`（`startup.c:883-916`）调 `processor_cpu_reinit`：在 `#if USE_APPLEARMSMP` 下 `wait_for_cpu_signal = true`，在 **RAPHAEL 命中的 `#else /* USE_APPLEARMSMP */` 分支（`startup.c:900-910`）`wait_for_cpu_signal = false`**（注释 `:901-908` 解释 AppleARMCPU 的 IPI handler 在从核启动后才注册，不能自旋等 self-IPI，引用 rdar://125383535）。
   - `processor_cpu_reinit`（`osfmk/kern/machine.c:520-579`）：
     - `:525` 调 `machine_cpu_reinit` → `osfmk/arm64/machine_routines.c:648-652` 调 `cpu_machine_init()` 和 `clock_init()`。
     - `cpu_machine_init`（`osfmk/arm/cpu_common.c:677-691`）在第 `:688` 调 **`PE_cpu_machine_init(cpu_data_ptr->cpu_id, !started)`**。
     - `machine.c:539` `ml_set_interrupts_enabled(TRUE)` 开中断；`:541-543` 只有 `wait_for_cpu_signal` 为真才调 `ml_wait_for_cpu_signal_to_enable`（`cpu_common.c:841-847` 用 `hw_wait_while_equals32(&cpu_signal, SIGPdisabled)` 自旋等待 IPI 清 `SIGPdisabled`）。非 AppleARMSMP 下此处不阻塞。
     - `:568` 调 `ml_cpu_up()`（`machine_routines.c:751-758` 在 `ml_cpu_up_processors` 位图置位）；`:575` 清 `processor->processor_instartup = false`；`:578` `thread_wakeup(&processor->processor_instartup)` 唤醒等待方。
   - 主控等待侧：`processor_wait_for_start`（`osfmk/kern/processor.c:850-901`）先查 `processor->processor_booted`（未 boot 则 `:853` panic），然后对 `processor_instartup` 循环 `assert_wait_timeout(..., boot_timeout_extended, NSEC_PER_SEC)` + `thread_block`（`:856-867`），超时（`THREAD_TIMED_OUT`）在 `:868-872` **panic** `"cpu %d failed to %s, waited %d seconds\n"`，或在 `:888-891` 因 `!processor->processor_online` panic。超时常量来源：`TUNABLE(uint32_t, cpu_boot_timeout_secs, "cpu_boot_timeout_secs", 1)`（`processor.c:837`，默认 **1 秒**）乘 `debug_cpu_performance_degradation_factor`（`:856-857`）。
   - **何时触发 IPI / IPI 在本路径上的位置**：`SIGPdisabled` 的清除发生在 IPI 中断处理 `cpu_signal_handler_internal`（`cpu_common.c:559-620`）中：`:579-584` 仅在收到 `disable_signal == FALSE` 的 IPI 时检查 `InitState | StartedState` 后原子清除 `SIGPdisabled`。跨核信号/调度 kick 走 `cpu_signal_internal`（`cpu_common.c` 内 `:488,498` 调 `ml_cpu_signal_deferred` / `ml_cpu_signal`）或 `PE_cpu_signal*`（见 §2.3 的断链）。`processor.c:176-186` 的 `ipi_test`（受 `CONFIG_XNUPOST` 宏保护，`MASTER.arm64.raphael` 的 `KERNEL_DEV` 含 `config_xnupost`，RELEASE 不含）会遍历 `processor_list` 调 `arm64_ipi_test()`（`osfmk/arm64/cpu.c:211-248`），若 `real_ncpus != 1` 用 `cpu_xcall`/`cpu_immediate_xcall` 测 IPI 并在 `arm64_ipi_test_timeout`（默认 **100 ms**，`cpu.c:208` `MACHINE_TIMEOUT(..., 100, MACHINE_TIMEOUT_UNIT_MSEC, ...)`）超时后 panic。

---

## 2. XNU 上层 CPU 启动调用链、`USE_APPLEARMSMP` 与链接状态

### 2.1 `USE_APPLEARMSMP` 与 `HAS_CLUSTER` 在 RAPHAEL 下的真实取值

- `board_config.h` 上游在 `42,68,129,154,178,208,231,249` 行定义 `#define USE_APPLEARMSMP 1`，每一处都在特定 Apple SoC（T6000/T6020/.../VMAPPLE 等）`#ifdef` 块内（例如 `231` 属于 `T6031` 块，`:234` 结束）。
- RAPHAEL 块在 `board_config.h:240-257`（应用后；`core/0001` patch `853-870`）只定义 `MAX_L2_CLINE=6`、`MAX_CPUS=8`、`MAX_CPU_CLUSTERS=2`、`CORE_NCTRS=2`（`:253-256`），**没有定义 `USE_APPLEARMSMP`，也没有定义 `HAS_CLUSTER`**；`RAPHAEL.h:45-59` 定义的是 `RAPHAEL/NO_MONITOR/NO_ECORE/__ARM_PAN_AVAILABLE__/ARM_ARCH_TIMER/__ARM_16K_PG__` 等，同样没有这两个宏。
- C 预处理规则：未定义宏在 `#if USE_APPLEARMSMP` 中为 `0`，故 `#if !USE_APPLEARMSMP` 为真；`#ifdef USE_APPLEARMSMP`（如 `osfmk/arm/cpu_common.c:890` 的 `ml_cpu_*_state_transition`/`ml_cpu_power_enable` 系列，`#else` 在 `:932-962` 全部为空操作）也为假。因此 RAPHAEL 命中：
  - `AppleARMSMP.cpp`：文件虽由 `iokit/conf/files.arm64:7` 以 `optional iokitcpp` 加入编译，但主体包在 `#if USE_APPLEARMSMP`（`:53` 到 `:558`）里 → **不产生任何符号**（所以 `AppleARMSMP.cpp:274` 那份用 `gPMGR->enableCPUCore` 的 `PE_cpu_start_internal` **不在当前 RAPHAEL 二进制里**；`docs/PRE-MORTEM.md:52` B6 提到的 `gPMGR->enableCPUCore` 是被宏裁掉的 Apple 分支实现，当前实际生效的是 `IOCPU.cpp:101`）。
  - `IOCPU.cpp`：`iokit/conf/files:85` 编译，`:68-237` 的 `#if !USE_APPLEARMSMP` 函数集（`IOCPUInitialize`、`PE_cpu_start_internal`、`PE_cpu_halt`、`PE_cpu_signal*`、`PE_cpu_machine_init`、`PE_cpu_machine_quiesce` 等）被编入，`is_IOCPU_disabled` 在 `:371-375` 返回 `false`（`IOCPU::start` 可用，`IOCPU::start` 在 `:424` 把 `_cpuNumber` 初始设为 0）。
  - `osfmk/arm64/cpu.c`：`osfmk/conf/files.arm64:45` 标准编译（`osfmk/arm/cpu.c` 在 pinned 树不存在）；`osfmk/arm/cpu_common.c`：`files.arm64:46`；`osfmk/arm/arm_init.c`：`files.arm64:51`（`optional config_pmap_ppl`，RAPHAEL `KERNEL_BASE` 含 `config_pmap_ppl`，见应用后 `MASTER.arm64.raphael:32`）；`osfmk/kern/processor.c`、`startup.c`：`osfmk/conf/files:175,189` `standard`。

### 2.2 完整调用链与每环参数/语义（当前树事实）

1. **早期初始化顺序（`osfmk/arm/arm_init.c`）**：
   - `ml_parse_cpu_topology()`（上游 `449` / 应用后 `474`）→ `master_cpu = ml_get_boot_cpu_number()`（`452`/`477`）→ 填 `BootCpuData` 栈顶和 `CpuDataEntries[master_cpu]` 的 `cpu_data_vaddr` 与 `cpu_data_paddr`（`455-465`，其中 PA 计算为 `args->physBase + ((uintptr_t)&BootCpuData - (uintptr_t)args->virtBase)`，`:463-465`）→ `cpu_bootstrap()`（`480`，arm64 为空实现 `cpu.c:310-312`）→ `rtclock_early_init()`（`482`）→ `kernel_startup_bootstrap()`（`485`）→ `cpu_init()`（`492`）→ `processor_bootstrap()`（`494`/应用后 `519`）→ `arm_vm_init(xmaxmem, args)`（`566`/应用后 `598`）→ `PE_init_platform(TRUE, &BootCpuData)`（`634`/应用后 `666`）→ `ml_map_cpu_pio()`（`642`/应用后 `674`）→ `cpu_timebase_init(TRUE)`（`650`/应用后 `682`）→ `PE_init_cpu()`（`657`/应用后 `689`）→ `fiq_context_init(TRUE)`（`658`/应用后 `690`）→ **`raphael_kernel_bringup(args)`（`core/0001` 插入，应用后 `714-719`，入口调用在 `:715`）** → `machine_startup(args)`（`677`/应用后 `720`）→ `machine_conf` 后 `kernel_bootstrap()`（`osfmk/arm64/machine_routines.c:506-522`）。
   - `processor_bootstrap`（`osfmk/kern/processor.c:237-289`）只初始化锁、`pset0`/`pset_node0` 并对 `master_processor` 调 `processor_init(master_processor, master_cpu, &pset0)`（`:288`），**不启动也不注册任何从核**。且它执行时 `arm_vm_init` 还没跑，`cpu_ttep` 尚未在 `arm_vm_init.c:1991` 赋值。
2. **正常从核启动链（若上层注册齐全）**：
   - `processor_boot`（`processor.c:1108-1165`）为非 master CPU 创建 `idle_thread`（`:1130-1132` `idle_thread_create(processor, processor_start_thread)`），然后 `:1159` 调 `processor_dostartup(processor, true)`（不等待启动完成，`:1155-1158` 注释说明并行启动）。
   - `processor_dostartup`（`processor.c:907-965`）：置 `processor_instartup = true`（`:928`）、更新 pset 状态，`ml_cpu_power_enable`/`ml_cpu_begin_state_transition`（`:952-953`，在 `cpu_common.c:935-957` 的 `#else USE_APPLEARMSMP` 下为空操作），`:956` 调 `cpu_start(processor->cpu_id)`。
   - `cpu_start`（`osfmk/arm64/cpu.c:876-949`）：若 `cpu == cpu_number()` 只做本核 `cpu_machine_init()`（`:885-888`）；否则对目标 `cpu_data_ptr = CpuDataEntries[cpu].cpu_data_vaddr`（`:878`）：
     - 设 `cpu_reset_handler = start_cpu_paddr`（`:894`，冷启动时该全局为 0，见 §1.3）；`!XNU_MONITOR` 下清 `cpu_nested_pmap`（`:895-897`，RAPHAEL 无 `XNU_MONITOR`）。
     - 选 `first_thread = startup_thread ?: idle_thread`（`:900-904`），写 `cpu_data_ptr->cpu_active_thread`（`:905`）、`thread->machine.CpuDatap`（`:906`）和 `pcpu_data_base_and_cpu_number`（`:907-909`）。
     - 可选 `configure_coresight_registers`（`:911`；函数 `:265-295` 在 `cpu_regmap_paddr` 与 `coresight_regs` 都为 0 时不做 MMIO——`adtlib.py:412` 克隆节点时剔除 `coresight-reg`，但若模板原节点自带 `coresight-reg` 且非 0 仍会尝试映射访问，实施时需留意）。
     - `:913-914` `flush_dcache` 刷 `CpuDataEntries[cpu]` 和整个 `cpu_data_ptr`。
     - **`:946` `PE_cpu_start_internal(cpu_data_ptr->cpu_id, (vm_offset_t)NULL, (vm_offset_t)NULL)`**：参数 1 是逻辑 `cpu_id`（`cpu_id_t`），参数 2、3 为 `NULL`；返回类型 `void`（`pexpert.h:391-394` `#if XNU_KERNEL_PRIVATE` 声明），无返回值错误码通道。
3. **非 AppleARMSMP 分支各环节实现与断链点**：
   - `PE_cpu_start_internal`（`IOCPU.cpp:101-107`）：`IOCPU *targetCPU = (IOCPU *)target; targetCPU->startCPU(start_paddr, arg_paddr);` → **把整数逻辑 id 当 `IOCPU*` 对象指针解引用 vtable**。`IOCPU` 为抽象基类（`IOCPU.h:58,84-88`），pinned 树内无子类；即便对象合法，`startCPU` 也是纯虚接口，要求外部提供实现。
   - 没有从核注册者：`IOCPUInitialize`（`IOCPU.cpp:70-86`）只初始化 `gIOCPUsLock`/`gIOCPUs` 数组与状态字符串；`IOCPU::start`（`:385-428`）设置 `setCPUNumber(0)`（`:424`）和 `kIOCPUStateUnregistered`（`:425`），而 `IOCPU` 类没有实例化来源。`ml_processor_register`（`machine_routines.c:1576-1731`）在 arm64 全树唯一调用者是 `AppleARMSMP.cpp:201`（被裁掉）。`processor_bootstrap` 也只初始化 `master_processor`。
   - 若在非 `USE_APPLEARMSMP` 下手动调 `ml_processor_register`（声明 `osfmk/arm/machine_routines.h:413`，结构体 `ml_processor_info_t` 字段说明在 `machine_routines.h:350-413`），它会：
     - 非 boot 核分配 `cpu_data_alloc(FALSE)`（`machine_routines.c:1595` → `cpu_common.c:750-766`：从 `pmap_steal_memory` 预分配的 percpu 区切槽，但 `:762` 调 `cpu_stack_alloc` 用 `kmem_alloc(kernel_map, ...)` 分配 IRQ/异常栈，`cpu.c:752,760`），`cpu_data_init`（`:1596`）；
     - 设 `cpu_id`（`:1610`）、`cpu_number = log_id`（`:1613`）、`cpu_data_register`（`:1614` → `cpu.c:842-855` 写 `CpuDataEntries[cpu].cpu_data_vaddr` 与 `cpu_data_paddr = ml_vtophys(cpu_data_ptr)`）、`cpu_phys_id`（`:1628`）、`cpu_tpidr_el0`（`:1643-1644`）、`real_ncpus` 自增（`:1714`）、`InitState` 标志（`:1717`）；
     - **在 `:1719-1728` `#if !USE_APPLEARMSMP` 分支内部直接调用 `processor_boot(processor)`**（注释 `:1720-1725` 说明外部 `processor_start` 在 AppleARMCPU 下是 no-op，故注册时直接 boot）。这意味着若走 `ml_processor_register`，**不能再额外循环调一次 `processor_boot`**（否则 `processor.c:1117-1118` `processor already booted` panic）。
     - 另外 `ml_processor_register` 开头的计数器检查有怪癖（`:1583,1589`：`static unsigned int reg_cpu_count = 0; if (OSIncrementAtomic(&reg_cpu_count) >= topology_info.num_cpus) return KERN_FAILURE;`——首核 `OSIncrementAtomic` 后计数为 1，若 `num_cpus` 为 1 会失败；对 8 核时共允许 `num_cpus - 1` 次成功注册、`log_id <= ml_get_max_cpu_number()` 于 `:1585` 校验）。实施时必须按其真实语义传参（尤其 `in_processor_info->log_id` 与 `cpu_id`/`phys_id` 的对应：`ml_processor_register` 在 `:1593` 用 `log_id` 和 `ml_get_boot_cpu_number()` 比较区分 boot CPU，在 `:1610` 把 `cpu_id` 写进 `cpu_data_t.cpu_id` 却在 `:1613` 用 `log_id` 写 `cpu_number`——因此传入的 `log_id` 与 `cpu_id` 应一致设为逻辑 CPU 编号，保证 `:1628` `phys_id` 与拓扑一致）。
4. **链接/导出状态核对**：
   - `PE_cpu_start_internal` 在 RAPHAEL 中**有定义**（`IOCPU.cpp:101`，来自被编译的 `IOCPU.cpp`），在 `config/IOKit.exports` 中未作为独立私有导出列出（不影响静态链接，仅影响 KPI 符号集）；`PE_cpu_start` **无 C 定义**，只有 `config/IOKit.exports:117` 别名指向会 panic 的 `PE_cpu_start_from_kext`（`IOCPU.cpp:94-98`）。`kernel.macho` 链接不因 `PE_cpu_start` 缺定义报错（无内部调用者），但若外部模块或新代码调用 `PE_cpu_start` 会经 `all-alias.exp` 链接到 panic 桩（`config/Makefile` 生成 `all-alias.exp` 由 `core/0001` 保留，见 patch `306-314`）。
   - 外部模块通过 `kernel/patches/xnu-11215.81.4/link/0001-add-external-module-object-link-hook.patch` 把 `EXTERNAL_MODULE_OBJECTS` 直接追加进 `nonltolink.filelist`/`link.filelist` 静态链接进 `kernel.macho`，所以只要符号是非 `static` 全局符号即可在静态链接时解析（不受 `Private.exports` KPI 导出表裁剪限制）：`_start_cpu`（`start.s:299` `.globl`）、`const_boot_args`（`arm_init.c:159` 非 static 全局，`__DATA, __const`）、`CpuDataEntries`（`osfmk/arm/cpu_common.c:64` 非 static 数组）、`kvtophys`（`osfmk/arm/pmap/pmap.c:6881`）、`ml_static_vtop`（`osfmk/arm64/arm_vm_init.c:420`）、`ml_vtophys`（`osfmk/arm64/machine_routines.c:2136`）、`phystokv`（`arm_vm_init.c:379`）、`ml_processor_register`（`machine_routines.c:1576`，非 static）均可在内核镜像链接中解析。`sm8150_cpu_start_core`/`sm8150_cpu_start_secondaries` 属于已链接的外部模块 `sm8150_cpu`（`drivers/soc/sm8150/cpu/module.json` sources 含 `src/sm8150_cpu.c`，符号 `sm8150_cpu_init` 做 link_check），在模块内部直接互调无需内核导出表放行。

---

## 3. 本仓 PSCI 驱动与 bringup 现状

### 3.1 PSCI `smc #0` 实现、函数号、参数打包与返回码

- **Function ID**（`drivers/soc/sm8150/cpu/include/sm8150_cpu.h:75-80`）：
  - `SM8150_PSCI_FN_VERSION = 0x84000000`（32-bit SMC 编码，bit30=0）；
  - `SM8150_PSCI_FN_CPU_ON = 0xc4000003`（**64 位 FN64 编码**，bit30=1；来源注释 `sm8150_cpu.h:20-25`：`include/uapi/linux/psci.h:26-48`、`drivers/firmware/psci/psci.c:35-39`）；
  - `SM8150_PSCI_FN_AFFINITY_INFO = 0xc4000004`（64 位 FN64）；`SYSTEM_OFF=0x84000008`、`SYSTEM_RESET=0x84000009`（32 位）。本仓 `CPU_ON`/`AFFINITY_INFO` 用 64 位 FN64 正确（32 位对应值会是 `0x84000003`/`0x84000004`，bit30 差 `0x40000000`）。
- **调用打包**：`sm8150_cpu_start_core(index, entry_point, context_id)`（`sm8150_cpu.c:284-311`）：
  - 检查 `cpu_state.initialized`（`:292`）、`index` 越界返回 `SM8150_CPU_ERR_INVALID_CORE`（`:295-298`）、`index == 0` 返回 `SM8150_CPU_ERR_BOOT_CORE`（`:299-301`）、`entry_point == 0` 返回 `SM8150_CPU_ERR_INVALID_ARGUMENT`（`:302-304`）。**注意：不检查 `entry_point` 的 4 字节指令对齐，也不区分 KVA/PA**——必须在外层保证传入合法物理地址。
  - `:305-306` `invoke_initialized(SM8150_PSCI_FN_CPU_ON, entry->mpidr, entry_point, context_id, &result)`：`target_cpu` = `entry->mpidr`（`0x0,0x100,...,0x700` 表在 `sm8150_cpu.c:19-68` 与 `sm8150_cpu_facts.h:6,11,16,21,26,31,36,41`）。
  - `invoke_initialized`（`sm8150_cpu.c:117-131`）调 `psci_call(ctx, function_id, arg0, arg1, arg2, result)`；`arg0`→`x1`、`arg1`→`x2`、`arg2`→`x3`（`sm8150_cpu.h:143-146` 注释）。
  - `smc #0` glue 在 `drivers/soc/sm8150/cpu/src/sm8150_cpu_backend.c:27-50`：`sm8150_cpu_smc_call` 在 `:30-33` 把 `function_id→x0`、`arg0→x1`、`arg1→x2`、`arg2→x3`，`:34-37` 把 `x4..x7` 清零，`:43-44` 执行 `asm volatile("smc #0")`，`:47` `*result = x0` 返回固件结果，传输返回 `0`（非 arm64 桩在 `:52-63` 返回 1）。conduit 强制 `SMC`（`sm8150_cpu.c:151-153`；DTS `method="smc"` 见 `sm8150_cpu.h:17` `sm8150.dtsi:627-629`）。
  - **返回值语义**：SMC 指令执行本身返回 0（backend 层），PSCI 固件结果在 `result`；`psci_result_to_status`（`sm8150_cpu.c:87-115`）把 `(int32_t)(uint32_t)result` 映射到 `enum sm8150_cpu_status`（`SM8150_CPU_OK` 对应 PSCI `SUCCESS=0`）。返回码定义在 `sm8150_cpu.h:86-96`：`SUCCESS=0`、`NOT_SUPPORTED=-1`、`INVALID_PARAMS=-2`、`DENIED=-3`、`ALREADY_ON=-4`、`ON_PENDING=-5`、`INTERNAL_FAILURE=-6`、`NOT_PRESENT=-7`、`DISABLED=-8`、`INVALID_ADDRESS=-9`（来源 `include/uapi/linux/psci.h:125-135`）。失败直接返回不 retry（`sm8150_cpu.c:307-310`）。
  - **异步性**：`CPU_ON` 返回 `SUCCESS` 只代表 ATF 接受了开机请求，从核异步开始执行；PSCI `AFFINITY_INFO(target_mpdir, 0)` 已实现于 `sm8150_cpu_affinity_info`（`sm8150_cpu.c:342-380`），参数 `x1=entry->mpidr, x2=0`（lowest affinity level 0，`sm8150_cpu.h:31-32`），返回亲和状态 `ON=0 / OFF=1 / ON_PENDING=2`（`sm8150_cpu.h:98-101`）。
- **`sm8150_cpu_start_secondaries`（`sm8150_cpu.c:313-340`）**：要求 `started_mask != NULL`（`:323`）与 `entry_point != 0`（`:326`），循环 `index = 1..7`（`:329`）调用 `sm8150_cpu_start_core(index, entry_point, context_id)`（`:331`）——**7 个从核共用同一个 `context_id` 参数**！任一核失败立即写 `*started_mask = mask` 返回错误（`:332-335`），成功则置 `1u << index` 位（`:336`），成功掩码为 `0xFE`。

### 3.2 `raphael_bringup.c` 当前 CPU/时钟流程与看门狗标记

- `raphael_bringup_init`（`drivers/board/raphael/bringup/src/raphael_bringup.c:157-342`）顺序：
  1. 校验 ops 回调非空（`:182-186`）与 `boot_args`（`raphael_boot_args_validate` `:88-144`，在 `raphael_bringup_init:187-190` 调用），保存 `boot_args` 副本到 `bringup_state`（`:191`）。
  2. 映射 GCC/RPMh RSC/CMD_DB/SPMI 各窗口（`:197-241`），初始化 clock-rpmh（`:254-267`）。
  3. SPMI arbiter + `platform` 后端初始化（`:283-287`）、SPMI/RTC/PON 平台 `platform_init` 与电源 trigger 绑定（`:288-304`）。
  4. CPU 部分：`sm8150_cpu_backend_init(&bringup_state.cpu_backend, ops->psci_call, ops->ctx)`（`:306-310`）→ `sm8150_cpu_init`（`:311-314`，内部发 `PSCI_VERSION` 并检查 >=0.2，`sm8150_cpu.c:154-169`）→ `sm8150_cpu_prepare_clocks()`（`:315-318`；实现在 `sm8150_cpu.c:262-282`，依次开 `GCC_CPUSS_DVM_BUS`、`GCC_CPUSS_GNOC`、`GCC_CPUSS_RBCPR` 三个 CPUSS 时钟，失败返回 `SM8150_CPU_ERR_CLOCK`）。`:321` 点亮早期屏幕阶段 `RAPHAEL_EARLY_STAGE_XNU_CPU`。
  5. **看门狗**：`:322-336` 映射 `SM8150_RAM_GUARD_WDT_BASE` 并检查 `SM8150_RAM_GUARD_WDT_EN_OFFSET` 的 `SM8150_RAM_GUARD_WDT_ENABLE` 位，若置位写 `SM8150_RAM_GUARD_WDT_DISABLE` 并打日志 `"bringup: ram guard watchdog disarmed"`。**这是 `sm8150_ram_guard` 的 RAM 守护看门狗撤防，不是 XNU CPU/PSCI 启动看门狗或 CPU_ON 相关标记**。
  6. `:337` `bringup_state.ready = 1u`，`:338-340` 打 `"bringup: ready"` 和 `RAPHAEL_EARLY_STAGE_XNU_READY` 后返回 `OK`。**全程没有调用 `sm8150_cpu_start_core` 或 `sm8150_cpu_start_secondaries`**（与 `kernel/subsystems/cpu/manifest.toml` `limits` 第 2 条 `"secondary entry point/context are still caller-supplied"` 一致）。

### 3.3 XNU `arm_init` 中 `raphael_kernel_bringup` hook 的位置与 MMU/页表/锁状态

- 位置：`core/0001` 在 `osfmk/arm/arm_init.c` 声明 `extern int raphael_kernel_bringup(boot_args *args)`（应用后 `arm_init.c:210`），在 **applied `:715`** 执行 `int bringup_status = raphael_kernel_bringup(args);`，非 0 则 `:716-718` `panic`，紧接着 `:720` 调 `machine_startup(args)`（上游 `:677`）。
- 相对顺序：它在 `processor_bootstrap()`（上游 `494` / 应用后 `519`）**之后**、在 `arm_vm_init(xmaxmem, args)`（上游 `566` / 应用后 `598`）**之后**，也在 `PE_init_platform(TRUE, &BootCpuData)`（应用后 `666`）、`ml_map_cpu_pio`（`674`）、`cpu_timebase_init(TRUE)`（`682`）、`PE_init_cpu`/`fiq_context_init`（`689-690`）之后，但在 `machine_startup` → `kernel_bootstrap()`（`machine_routines.c:521`）**之前**。
- **MMU/页表状态**：MMU 早已开启（`start.s` 在跳入 `arm_init` 前 `:747-749` 开了 MMU/缓存）；`arm_vm_init` 已完成并把 `TTBR1_EL1` 设为 `cpu_ttep`（`arm_vm_init.c:2180` `set_mmu_ttb_alternate(cpu_ttep & TTBR_BADDR_MASK)`；`set_mmu_ttb_alternate` 写 `TTBR1_EL1`，见 `machine_routines_asm.s:271-280`），把 `TTBR0_EL1` 设为 `invalid_ttep`（`:2184` `set_mmu_ttb(...)`；`set_mmu_ttb` 写 `TTBR0_EL1`，见 `machine_routines_asm.s:291-300`），`:2187` `kva_active = TRUE`，`:2192` 注释明确 `"From here on out, we're off the bootstrap translation tables"`。因此 hook 处：
  - 内核代码/数据/线性 physmap 都通过 **TTBR1（`cpu_ttep`）** 的高 KVA 映射访问，**TTBR0 当前是 `invalid_ttep` 而非早期 bootstrap V=P 表**；
  - `entry_point` 换算：`kvtophys`（`pmap.c:6881-6896`，先 `mmu_kvtop` AT 指令再 `pmap_vtophys(kernel_pmap, va)`，查不到映射返回 `0`）或 `ml_vtophys`（`machine_routines.c:2136-2139` 直接包 `kvtophys`）均可用于内核 KVA；对静态内核文本符号（跳板函数地址）更贴合 XNU 先例的是 `ml_static_vtop`（`arm_vm_init.c:420-432` 查 `ptov_table` 并回退 `va - gVirtBase + gPhysBase`；XNU 自己在 `cpu.c:1228` 用它换算 `&start_cpu`）。无论用哪个都必须检查返回 PA 非 0 且 4 字节对齐后再发 SMC。
  - **从核执行 `common_start` 用的 `bootstrap_pagetables` 仍然有效**：它是 `arm_vm_init.c:86` 的全局数组（`SECURITY_READ_ONLY_LATE`），不会被 `arm_vm_init` 释放覆盖；从核在自己的 `start_cpu` 里重建 `TTBR0=bootstrap_pagetables` V=P 映射、再把 `TTBR1` 切到全局 `cpu_ttep`（`start.s:666-672,719-722`），不依赖主核当前 TTBR0 是什么。
- **锁/调度/VM 分配状态（决定不能在这里直接 `ml_processor_register`）**：
  - bootstrap 线程 `preemption_count = 0`（上游 `arm_init.c:479`），中断自 `start_first_cpu` `DAIFSet`（`start.s:470`）后尚未由 `ml_set_interrupts_enabled(TRUE)` 开启（开中断发生在后续 IOKit/调度初始化）；`lck_mtx_t`/`simple_lock` 初始化已完成（`processor_bootstrap` 在上游 `494` 已跑），可以拿锁，但**内核虚拟内存分配器尚未建 `kernel_map`**：`vm_mem_bootstrap()` 在 `kernel_bootstrap` 里才调用（`osfmk/kern/startup.c:436-437`），其中 `vm_init.c:132` 调 `kmem_init`，`osfmk/vm/vm_kern.c:4096,4110` 才创建 `kernel_map = vm_map_create_options(...)`。
  - 而 `cpu_data_alloc(FALSE)` 会调 `cpu_stack_alloc` → `kmem_alloc(kernel_map, ...)`（`cpu.c:752,760`），`processor_boot` 会调 `idle_thread_create`（`processor.c:1131`）。**在 `arm_init:715` 的 bringup hook 里直接做 `ml_processor_register` 或分配 `cpu_data`/栈/idle 线程属于在 `kernel_map` 建立前使用它**。此外在 `arm_init` hook 里发 PSCI `CPU_ON` 若用尚未注册的 `cpu_data` 更是无源之水。

---

## 4. 拓扑匹配与 `cpus`/`cpumask`/`"state"` 语义核对

### 4.1 ADT 注入与 `ml_parse_cpu_topology` 的 `num_cpus`/`phys_id`

- ADT 注入端：`boot/adt/adtlib.py:364-456` `_apply_cpu_facts`：
  - 从 `board.toml [cpu]` 解析 `mpidrs`（`:319-351`，要求 `0x` 前缀 hex、`<=0xFFFFFFFF`、互不重复）；保留模板属性宽度用 `struct.pack("<I"/"<Q", value)`（`:300-316`）；`reg` 在 `:439` 写入 `mpidrs[index]`，`state` 在 `:443` 写 `b"running\0"`（`index==0`）或 `b"waiting\0"`（其余）；新增克隆节点（`:415-432`）的 `state` 先设 `waiting`（`:426`），并写 `cpu-id`（`:427` `struct.pack("<I", index)`）和 `die-cluster-id`（`:445`）。因此 `cpu1` 的 `reg` 4 字节正是 `00 01 00 00`（与实测一致，本卡测试以常量记录而不读私有文件）。
- `ml_parse_cpu_topology`（`osfmk/arm64/machine_routines.c:1121-1323`）：
  - 读 `cpus` boot-arg（默认 `cpu_boot_arg = MAX_CPUS = 8`）与 `cpumask`（默认 `ULLONG_MAX`），见 `:1125-1132`；两者同时给会置 `cpu_config_correct = false`（`:1134-1138`），稍后在 `arm_init`（上游 `637-640` / 应用后 `669-672`）触发 panic `"The cpumask=N boot arg cannot be used together with cpus=N, and the boot CPU must be enabled"`。
  - `ml_is_boot_cpu`（`:1055-1069`）只检查 `"state"` 属性 `strncmp(prop, "running", propSize) == 0`（`:1064`）。**`"waiting"` 不会被跳过**：循环遍历 `/cpus` 每个子节点（`:1152`），`is_boot_cpu` 只用于：① `cpumask` 禁用 boot CPU 时报 `cpu_config_correct=false`（`:1159-1161`）；② 跳过 `!is_boot_cpu && !cpu_enabled` 的非 boot CPU（`:1164-1166`）；③ `cpus=N` 限制下为非 boot CPU 预留最后一个槽位给尚未加入的 boot CPU（`:1174-1176`）；④ 最后把 `is_boot_cpu` 记录进 `topology_info.boot_cpu` 与 `boot_cluster`（`:1270-1274`），并在末尾 `assert(topology_info.boot_cpu != NULL)`（`:1304`）。
  - `cpu->cpu_id = topology_info.num_cpus++`（`:1183`）+ `assert(cpu->cpu_id < MAX_CPUS)`（`:1184`），`cpu->phys_id = (uint32_t)ml_readprop(child, "reg", ML_READPROP_MANDATORY)`（`:1190`）。
  - **结论确认**：默认无 `cpus`/`cpumask` 参数时，当前 ADT 的 8 个节点（1 个 `"running"` + 7 个 `"waiting"`）**全部计入 `topology_info.num_cpus = 8`**，`boot_cpu` 指向 `cpu0`（逻辑 id 0）；`"waiting"` 不会导致 `num_cpus` 变成 1。只有当 `cpus=1`（`num_cpus >= 1` 时在 `:1177` break）或 `cpumask` 把非 boot 位清 0 时，拓扑才会缩减到 1 核。
  - 附带事实（`!HAS_CLUSTER` 下 cluster 映射）：`:1221-1225` `#if HAS_CLUSTER` 用 `MPIDR_CLUSTER_ID`（`MPIDR_AFF1` 宏见 `machine_routines.c:103`），`#else` 用 `phys_cluster_id = (cpu->cluster_type == CLUSTER_TYPE_P)`（E 映射 0、P 映射 1）；`adtlib.py:395` 要求模板 `cluster-type` 为 `E`/`P` 且克隆保留原值，`:1227-1238` 建逻辑 cluster_id（≤ `MAX_CPU_CLUSTERS=2`，`board_config.h:255`），在模板 E/P 都存在时得到 2 个逻辑 cluster（P/E 属性来自 D22AP 模板，仅作 XNU 调度 pset 分组，不代表 SM8150 物理有 P/E 核）。

### 4.2 MPIDR/`reg`/`ml_get_cpu_number`/`target_cpu` 字节序结论汇总表

| 层 | 读取/编码规则 | 对 `cpu1` 的实际数值 | 结论 |
| --- | --- | --- | --- |
| 本仓 ADT `reg` 文件字节 | `struct.pack("<I", 0x100)`（`adtlib.py:310,439`） | 字节 `00 01 00 00` | 与实测一致，小端 |
| XNU `ml_readprop` → `phys_id` | 原生 LE `uint32` 解引用（`machine_routines.c:1020-1021`） | `0x00000100` | **不做字节交换** |
| `ml_get_cpu_number` 匹配掩码 | `& (MPIDR_AFF1_MASK \| MPIDR_AFF0_MASK)` = `0xFFFF`（`:1385`，宏 `proc_reg.h:949-954`） | `0x100` → 返回索引 `1` | 与硬件 `MPIDR_EL1` 的 AFF1:AFF0 对应（前提是硬件 MPIDR 与 DTS `reg` 一致） |
| `start.s` `reset_vector` 匹配（无 `HAS_CLUSTER`） | `MPIDR & 0xFF`（`start.s:149`）比 `cpu_phys_id`（`:156-157`） | 硬件侧变 `0`，与 `0x100` 不匹配，却等于 slot 0 的 `0` | **失配**：错配到 cpu0 槽位或空转 |
| PSCI `CPU_ON` `target_cpu`（x1） | 本仓 `sm8150_cpu.c:305` 传 `entry->mpidr` | `0x100` | 正确；不能传逻辑索引 `1`、AFF0-only 值或 `bswap32` 值 |
| PSCI `CPU_ON` `entry_point`（x2） / `context_id`（x3） | `sm8150_cpu.c:305-306` → SMC `x2`/`x3`（`sm8150_cpu_backend.c:32-33`） | `entry_pa` 物理地址 / `context_id` | `context_id` 在从核入口出现在 `x0`；`_start_cpu` 不读 `x0` |

注：`board.toml` 的 `mpidr` 数值本身来自 Linux DTS `reg` 抄录（`board.toml` 各 core `source` 指向 `arch/arm64/boot/dts/qcom/sm8150.dtsi:80-102` 等；Linux arm64 DT 的 CPU `reg` 按惯例即 MPIDR 低位 affinity 值，此处 AFF1 编码与 `sm8150_cpu.h:13` 一致）。真机读取 `MPIDR_EL1` 验证 AFF1=核号、AFF0=0 仍是 L5 待确认项（尚未真机执行到读 MPIDR 并比对拓扑的阶段）。

---

## 5. 最小接线方案提案（仅文本，不落盘代码）

### 5.1 方案选型对比与单一推荐机制

**先明确三个“不能裸用”的路径**（均有上文源码证据）：

1. **直接在早期 `raphael_bringup_init`（或 `arm_init:715` hook）里调 `sm8150_cpu_start_secondaries` 跳 `_start_cpu` 或 `reset_vector`**：不可行——
   - `_start_cpu` 需要 `x20=boot_args PA`、`x21=cpu_data PA`（`start.s:315-316`），PSCI 不会提供，而 `sm8150_cpu_start_secondaries` 给 7 核传同一个 `context_id`；
   - `reset_vector` 因 `HAS_CLUSTER` 未定义错配 MPIDR 且冷启动 `start_cpu_paddr` 为 0；
   - 此时 `kernel_map` 尚未创建（在后续 `kernel_bootstrap` → `vm_mem_bootstrap` 里），且非 AppleARMSMP 路径没有任何已注册的从核 `cpu_data`/`CpuDataEntries[i]`，从核即使被点亮也无从进入 XNU `arm_init_cpu`（`cpu_active_thread` 为空会导致 `machine_set_current_thread` 崩溃）。
2. **在 `processor_bootstrap` 里启动从核**：不可行——`processor_bootstrap` 在 `arm_vm_init` 之前执行（`arm_init.c` 上游 `494` vs `566`），`cpu_ttep` 尚未赋值（`arm_vm_init.c:1991`），`start_cpu` 暖路径 `start.s:719-722` 加载 `cpu_ttep` 会拿到 0，导致 `TTBR1` 无效而崩溃。
3. **走 pinned `reset_vector` 靠 `CpuDataEntries` 自匹配**：需同时修 `start.s:149` 掩码为 `0xFFFF`（或 `MPIDR_AFFINITY`）、修冷启动 `cpu_reset_handler`（`cpu.c:894/1228`）非零、并保证 `CpuDataEntries` 的 PA 匹配。改动面涉及汇编入口语义，不如受控跳板小。

**推荐单一最小机制：PSCI `CPU_ON` + 无栈二级跳板 → `_start_cpu`，挂在 `PE_cpu_start_internal` 回调链上，从核注册放在 `kernel_map` 建立之后。**

理由与自洽性：
- `ml_processor_register`（在非 `USE_APPLEARMSMP` 下于 `machine_routines.c:1727` 内部调用 `processor_boot`）天然按“每核分配并初始化 `cpu_data`、栈、`cpu_tpidr_el0`、`CpuDataEntries`（含 PA）→ 创建 `idle_thread` → `processor_dostartup` → `cpu_start` → `flush_dcache` → `PE_cpu_start_internal`”的顺序执行；调用 `PE_cpu_start_internal` 的那一刻，`cpu_data` 的 PA（`CpuDataEntries[target].cpu_data_paddr`，由 `cpu.c:854` `ml_vtophys` 填入）、`intstack_top`/`excepstack_top`/`cpu_tpidr_el0`/`cpu_active_thread` 已全部就绪，XNU 还刚在 `cpu.c:913-914` 刷完 D-cache。这比在 bringup 里手工拼 `cpu_data_t` 字段、自己分配栈、自己设 `TPIDR` 少得多自造机制，直接复用 XNU 自身的 per-cpu 初始化契约。
- 由于 `ml_processor_register` 内部已调 `processor_boot`（`machine_routines.c:1727`），上层注册步骤**只做一次 `ml_processor_register`**，不得再对同一核额外调 `processor_boot`（否则 `processor.c:1118` panic）。

### 5.2 入口函数：受控二级跳板（不用 `start_first_cpu`、不裸跳 `_start_cpu`）

- **跳板入口位置与源语言形式**：放在外部内核模块 glue 的 `.c` 文件中，用 `__attribute__((naked, used, aligned(4)))` 函数加 basic inline asm（`module.json` 的 `sources` 后缀白名单只有 `.c/.cc/.cpp/.cxx`，见 `kernel/module_contract.py:39` 与 `:384`，不接受 `.s` 文件；RAPHAEL 已用 `-fno-ptrauth-calls/returns/intrinsics` 无 PAC/BTI）。在 Mach-O arm64 下 C 符号带前导下划线，所以内联汇编引用 `_start_cpu` 与 `_const_boot_args`（对应 `start.s` 的 `EXT(start_cpu)` 于 `:299-300`、`EXT(const_boot_args)` 于 `:174`；`const_boot_args` 是 `arm_init.c:159` 全局变量，`arm_init.c:368` 已拷贝 `*args`）。
- **跳板逻辑（提案文本伪汇编，约 4~5 条指令）**：

  ```asm
  // PSCI CPU_ON 进入时：MMU off，PC 为物理地址，x0 = context_id (= cpu_data PA)
  mov     x21, x0                          // x21 = cpu_data PA（满足 start.s:316/331）
  adrp    x20, _const_boot_args@page        // V=P 下 PC 相对计算 -> x20 = const_boot_args PA（同 start.s:174）
  add     x20, x20, _const_boot_args@pageoff
  adrp    x16, _start_cpu@page              // 取 _start_cpu 物理地址（start.s:324-325 应用后）
  add     x16, x16, _start_cpu@pageoff
  br      x16                               // 跳 _start_cpu；由它设 lr=arm_init_cpu 并进局部 start_cpu
  // 不返回；使用 br 不用 bl（不需要返回地址，x30 不被污染也无妨）
  ```

- **栈对齐与 `SP` 要求**：跳板自身**不读写栈、不压栈**，因此不依赖 ATF 传入的初始 `SP`；`_start_cpu` → 局部 `start_cpu` 在 `start.s:335-351`（应用后 `360-376`）自行用 `cpu_data->excepstack_top`/`intstack_top` 设置 `SP_EL1`/`SP_EL0`。这两个栈顶由 `cpu_stack_alloc`（`cpu.c:757,765`）分配，位于 `.align 14`（16 KiB，`osfmk/arm/data.s:44`）对齐的栈布局约定与 AAPCS64 `SP % 16 == 0` 要求之内，模型测试同时校验 16 字节对齐拒绝非对齐值。若 ATF 投递的 `SP` 非 16 字节对齐也不影响，因为跳板和 `start_cpu` 在换栈前不压栈（`set_mmu_ttb` 叶函数也不碰栈）。
- **对齐与物理地址属性**：`entry_point` 取跳板函数的**物理地址**（AArch64 指令 4 字节对齐，`start.s:298,305` `.align 2`；`boot/device/layout.py:627` 同样用 `& 3` 校验入口对齐），不能用 KVA。跳板先不要假定 EL2 兼容：XNU `start_cpu` 访问 `SPSel`/`SP_EL1`/`TTBR0_EL1`/`TCR_EL1`/`SCTLR_EL1`/`MAIR_EL1`/`VBAR_EL1` 等 EL1 系统寄存器，**要求从核已进入 EL1（或 ATF 投递的 EL 允许这些 EL1 访问）**。SM8150 ATF 的 PSCI `CPU_ON` 实际投递异常级别（NS EL1 还是 NS EL2）属于真机未验证事实（`sm8150_cpu.h` 头部 `Pending evidence` 也注明 ATF/PSCI 行为未真机验证）：若实测投递在 EL2，跳板需在最前面加标准 EL2→EL1 降级序列（设 `HCR_EL2.RW=1`、`SPSR_EL2`/`ELR_EL2` 后 `eret` 到跳板内 EL1 标签）——建议实施卡把“跳板是否含条件 EL2→EL1 处理”留为单变量实测判决点，先读/记录入口 `CurrentEL`（`mrs x?, CurrentEL` 写观测内存后循环）再定，不拍脑袋盲加降级。

### 5.3 `entry_point` 与 `context_id` 求法（及为何不能直接用 `sm8150_cpu_start_secondaries`）

- `entry_point`（SMC `x2`）：
  - 计算 API：跳板是静态链接进内核镜像文本的函数符号，推荐用 `ml_static_vtop((vm_offset_t)&raphael_psci_secondary_tramp)`（`arm_vm_init.c:420-432`，XNU 自身在 `cpu.c:1228` 对 `&start_cpu` 用的就是 `ml_static_vtop`；此时 `ptov_table`/`gVirtBase`/`gPhysBase` 在 `arm_vm_init` 后均已就绪），或通用页表查询 `kvtophys`（`pmap.c:6881-6896`，返回 0 表示无映射）。**不要用 `phystokv` 或裸 `virt - phys` 猜静态文本偏移**（`phystokv` 是 PA→KVA 反方向，`arm_vm_init.c:379-392`）。
  - 调用前检查：`pa != 0` 且 `(pa & 3) == 0`（`sm8150_cpu.c:302` 只查 0，不查对齐）。在调用前对跳板代码所在 cache line 做 clean to PoC（若文本页尚未保证对无缓存一致性的 ATF/新核可见，参照 XNU 在 `cpu.c:913-914` 刷 `cpu_data` 的做法做 D-cache clean 并 `dsb`）。
- `context_id`（SMC `x3` → 从核入口 `x0`）：
  - 传 **该目标核 `cpu_data_t` 的物理地址**：在 RAPHAEL `PE_cpu_start_internal(cpu_id_t target, vm_offset_t start_paddr, vm_offset_t arg_paddr)` 中，`target` 就是 `cpu.c:946` 传入的逻辑 `cpu_id`（忽略恒为 `NULL` 的 `start_paddr`/`arg_paddr`），直接取 `CpuDataEntries[(unsigned int)target].cpu_data_paddr`（`cpu_data_register` 已在 `cpu.c:854` 用 `ml_vtophys` 填好）。
  - 自洽闭环：`CPU_ON` SMC 把 `context_id` 放 `x3` → PSCI 从核入口把 `context_id` 放 `x0` → 跳板 `mov x21, x0` → `_start_cpu` → 局部 `start_cpu` 用 `x21` 作 `cpu_data` PA 读 `cpu_tpidr_el0`/`excepstack_top`/`intstack_top`（`start.s:327,335,349`），并在 `arm_init_tramp` 里 `phystokv(x21)` 得到同一个 `cpu_data` 的 KVA 传给 `arm_init_cpu(cpu_data_ptr, ...)`（`start.s:865-871` → `arm_init.c:688`）。入口函数与 `context_id` **严格自洽，不混用索引和指针**。
- **为什么不用现成的 `sm8150_cpu_start_secondaries(entry_point, context_id, &mask)`**：它把单一 `context_id` 传给全部 7 核（`sm8150_cpu.c:329-331`），若 `context_id` 是 `cpu_data` PA，7 个核会共用同一个 `cpu_data`、同一份栈，直接互相踩踏。最小接线应在 RAPHAEL 的 `PE_cpu_start_internal` 内**每次只启动 `target` 对应的那一颗核**，调已有的单核接口 `sm8150_cpu_start_core(target, tramp_pa, cpu_data_pa)`（`sm8150_cpu.c:284`；注意单核接口本身拒绝 `index==0`，而 `PE_cpu_start_internal` 正常也只被非当前核调用，`cpu.c:885-889` 已对 `cpu == cpu_number()` 走本核分支而不进 `:946`）。`sm8150_cpu_start_secondaries` 留给将来若扩展成“接受 per-index context 表”的可移植 API 改造（由实施卡另行裁决，不在本卡改它）。

### 5.4 把从核注册与 `PE_cpu_start_internal` 接起来的最小上层 glue

当前 RAPHAEL 的 `IOCPUInitialize`（`IOCPU.cpp:70-86`）不注册 CPU。要让 `processor_boot → cpu_start → PE_cpu_start_internal` 链转起来，最小需要两处配套（提案文本，供后续实施卡立项）：

1. **替换/覆盖 RAPHAEL 下的 `PE_cpu_start_internal` 与 `IOCPU.cpp` 里同样把整数 `target` 当 `IOCPU*` 的函数**（用 `#if defined(RAPHAEL)` 在 XNU 补丁中分流，不动 Apple 配置行为；通过 `tools/xnu-tree` 正规生成补丁）：
   - `PE_cpu_start_internal`：忽略 `start_paddr/arg_paddr`（`cpu.c:946` 传 0），用 `target` 查 `CpuDataEntries[target].cpu_data_paddr` 与 `ml_static_vtop` 的跳板 PA，调 `sm8150_cpu_start_core`；返回非 `SM8150_CPU_OK`（含 `ALREADY_ON(-4)`/`ON_PENDING(-5)` 等映射状态）时 `panic` 或记录错误并保持 `processor_instartup` 让 XNU `processor_wait_for_start` 按 1 秒超时 panic（推荐显式 panic 带 PSCI 返回码，避免静默）。函数返回类型为 `void`，与 `pexpert.h:391` 一致。
   - `PE_cpu_machine_init`（`IOCPU.cpp:146-188`）：非 AppleARMSMP 版在 `:148` 用 `OSDynamicCast(IOCPU, (OSObject *)target)`，同样会因整数 `target` 崩溃。RAPHAEL 分支需要改为不依赖 `IOCPU*` 的最小实现：调用既有 `ml_cpu_up()`/平台回调语义并对 boot CPU 与从核保持 `machine.c:532-535` 注释假设（`processor_cpu_reinit` 之后由 `processor_cpu_reinit` 自己调 `ml_cpu_up()`，`machine.c:568`，所以非 AppleARMSMP 下不要在 `PE_cpu_machine_init` 重复置 `ml_cpu_up_processors` 导致 `ml_cpu_up` 的 `assert(!bit_test(...))` 失败——见 `machine_routines.c:755` 断言）。具体最小语义由实施卡对照 `cpu_common.c:677-691` 与 `machine.c:525-579` 写清并做主机测试。
   - `PE_cpu_signal`/`PE_cpu_signal_deferred`/`PE_cpu_signal_cancel`（`IOCPU.cpp:119-143`）：同样按整数 `target` 查 `ml_get_topology_info()->cpus[target].phys_id`（参考 `AppleARMSMP.cpp:332-350` 用 `topology_info->cpus[target_to_cpu_id(target)]` 的做法），发往 RAPHAEL 的 **GICv3 SGI** 发送函数（依赖 B5，见 §5.6），不要落到 `ml_cpu_signal`（无 `HAS_IPI` 时 panic，`machine_routines.c:253`）或 `IOCPU::signalCPU`（空操作或野指针）。
2. **从核注册触发点（在 `kernel_map` 就绪后）**：需要一个最小 CPU 注册步骤遍历 `0 .. ml_get_cpu_count()-1`，跳过 `ml_get_boot_cpu_number()`（boot CPU 已在 `processor_bootstrap` 初始化且 `CpuDataEntries[master_cpu]` 在 `arm_init.c:462-465` 填好），为其余逻辑 CPU 构造 `ml_processor_info_t`（`log_id` 与 `cpu_id` 取逻辑编号，`phys_id` 取 `ml_get_topology_info()->cpus[i].phys_id`，`cluster_id`/`cluster_type` 等取自 `topology_info`）调 `ml_processor_register`（`machine_routines.c:1576`）。注意 `ml_processor_register` 内部 `:1727` 会调 `processor_boot`，所以它会自动驱动从核启动；注册后再由 XNU 原有 `processor_wait_for_start` 等待各核 `processor_instartup` 清零确认 online。
   - 触发位置可选在 `kernel_bootstrap` 的 `vm_mem_bootstrap`（`startup.c:437`）之后、`sched_startup`/从核调度使用前（实施卡选定精确挂点；早期 `arm_init:715` bringup hook 只保留现有 PSCI 探测 + CPUSS 时钟准备，可选保存 `cpu_psci_ready` 标志，不在这里发 `CPU_ON`）。
   - `ml_processor_register` 内 `machine_routines.c:1589` 的 `reg_cpu_count` 计数器逻辑（首核后计数为 1，上限 `topology_info.num_cpus`）和 `log_id` 校验按现状可容纳 `num_cpus-1` 个非 boot 核注册，但实施卡必须核对该计数器对每次 `ml_processor_register` 调用都 `OSIncrementAtomic`（包括若未来被 boot CPU 调用一次也会消耗计数）的边界。

### 5.5 启动超时、失败判据与禁止无依据 sleep/retry

- **禁止盲目 `delay`/sleep 重试**：现有 PSCI 模块设计就是“失败立即传播、不重试无延迟”（`sm8150_cpu.h:143-147` 注释与 `sm8150_cpu.c` 实现）。
- **第一层（SMC 同步返回）**：检查 `sm8150_cpu_start_core` 返回的 `enum sm8150_cpu_status`（`sm8150_cpu.h:103-121`）。`CPU_ON` 返回 PSCI `SUCCESS(0)` 仅表示请求被接收；`ALREADY_ON(-4)`/`ON_PENDING(-5)`/`INVALID_PARAMS(-2)`/`DENIED(-3)` 按各自语义失败处理，不循环重发 SMC。
- **第二层（可选 PSCI 电源状态确认）**：如需确认固件侧已上电，用已有的 `sm8150_cpu_affinity_info(index, &state)`（`sm8150_cpu.c:342-380`）轮询状态从 `OFF(1)`/`ON_PENDING(2)` 变 `ON(0)`（`sm8150_cpu.h:99-101`）。轮询必须有单调时钟硬截止时间（用已就绪的 `mach_absolute_time()` 时间基：在 `arm_init` hook 之后 `cpu_timebase_init(TRUE)` 已完成于 `arm_init.c:650`/应用后 `682`，后续注册阶段时间基更早已可用），超时上界复用 XNU 已有的 `cpu_boot_timeout_secs` TUNABLE（默认 **1 秒**，`osfmk/kern/processor.c:837`）而不另造无出处的新毫秒数；不把 `AFFINITY_INFO == ON` 等同于 XNU online（它只说明 PSCI 电源态 ON，从核可能卡在跳板或异常里）。
- **第三层（XNU 真正 online 判据）**：复用 XNU 原生 `processor_wait_for_start`（`osfmk/kern/processor.c:850-901`）等待 `processor->processor_instartup` 清零，其超时（默认 1 秒 × `debug_cpu_performance_degradation_factor`）在 `processor.c:868-872` panic 并在 `:888-891` 检查 `processor_online`；单核完成标志对应 `processor_cpu_reinit` 的 `ml_cpu_up()`（`machine.c:568`）与 `processor_instartup=false`/`thread_wakeup`（`machine.c:575-578`）。早期诊断若需要肉眼判据，可在跳板或 `arm_init_cpu` 后观测点写一个 per-cpu 内存进度字（`__sync`/`dmb` 保证可见）供主核轮询并配合 `AFFINITY_INFO`/死机屏幕色判定，同样必须有 `mach_absolute_time()` 截止时间。

### 5.6 GIC SGI IPI 最小依赖（与 B5 的耦合）

- **入口启动本身（到 `arm_init_cpu` 前半段）不强依赖 IPI**：从核经跳板 + `_start_cpu` 进入 `arm_init_cpu` 时 `DAIF` 在 `common_start` 后仍按默认关中断路径运行，且 `!USE_APPLEARMSMP` 下 `processor_start_thread` 的 `wait_for_cpu_signal` 为 `false`（`startup.c:909`），跳过 `ml_wait_for_cpu_signal_to_enable` 自旋。
- **但“从核上线并稳定留在 XNU SMP”依赖 GIC SGI IPI，B5 是硬前置/并行阻塞项**：
  1. `processor_cpu_reinit` 在 `machine.c:539` 会 `ml_set_interrupts_enabled(TRUE)` 打开 IRQ/FIQ；若 GIC CPU interface / Redistributor / Distributor 未初始化或未路由，中断控制器状态不确定。且 `PE_cpu_machine_init`/`PE_cpu_signal*` 现状会崩或空转（见 §5.4）。
  2. `ml_cpu_signal`（`machine_routines.c:248-255`）在未定义 `HAS_IPI` 时是 `__dead2` 并 `panic("Platform does not support ACC Fast IPI")`（`HAS_IPI` 是 Apple ACC 私有快速 IPI 宏，RAPHAEL 未定义，不可开启）。
  3. `ml_processor_register` 在 `machine_routines.c:1684` 把 `*ipi_handler_out` 设为 `cpu_signal_handler`（实现 `cpu_common.c:545` 一带，内部调 `cpu_signal_handler_internal` `cpu_common.c:559-620`）；这个 handler 必须被接到 SM8150 **GICv3 SGI** 中断向量分发路径上，才能真正处理 `SIGPdisabled` 清除、`SIGPxcall`/`SIGPast` 等跨核信号。普通 IPI（跨核调度唤醒、`cpu_xcall`、后续 `arm64_ipi_test` 100 ms 超时测试 `cpu.c:208-242`）也必须走 SGI 而非 Apple Fast IPI 系统寄存器。
  4. 依赖 B5（`docs/PRE-MORTEM.md:51`）：RAPHAEL 当前未定义 `HAS_GIC_V3`（该宏仅见 `VMAPPLE.h:40`），`pe_init_fiq`/`pe_fiq.c` GIC 路径不可用，ADT 里 Apple `/arm-io/aic` 节点不是 SM8150 GICv3（SM8150 GIC 资源基址应取 pinned Linux `arch/arm64/boot/dts/qcom/sm8150.dtsi` 的 `gic@...` 节点，实施卡另按 DTS 行号取证，本卡不凭空写 GIC 基址/偏移常量）。最小 GIC 子集由 B5/中断实施卡提供：GICv3 系统寄存器接口使能（CPU interface `SRE`/Group1 使能）、对应从核 Redistributor 唤醒、SGI 发送（针对目标 `MPIDR` affinity 的 SGI 路由）以及把收到的 SGI IRQ 分发到注册的 `ipi_handler`（`cpu_signal_handler`）。在这些就绪前，**CPU_ON 最多只能证明从核进入 `_start_cpu`/自旋或跑完无中断依赖的早期汇编阶段，不能宣称 XNU SMP 8 核 online**。

### 5.7 实施文件归属、`daily` 保护与验证分层建议（供主控后续立实施卡裁决）

- **分层归属（不违反模块边界与单一事实来源）**：
  - **纯可移植逻辑（可 host test）**：PSCI 目标选择、4 字节对齐/非零/`index != 0` 参数守卫、CPU_ON 参数封包与返回码映射、带 `mach_absolute_time` 截止时间的 AFFINITY_INFO/进度轮询状态机（抽象出时钟回调）→ 放 `drivers/soc/sm8150/cpu` 的 portable `.c`（硬件 MPIDR/核数事实只从现有 `sm8150_cpu_facts.h`/`board.toml` 来，不重复硬编码新表）或 `drivers/protocol/` 的独立协议状态机。相应纯逻辑用 C 主机测试 + 本卡 Python 双模型覆盖。
  - **XNU 胶水/跳板/入口与回调**：RAPHAEL 分支的 `PE_cpu_start_internal`/`PE_cpu_machine_init`/`PE_cpu_signal*` 分流、naked 二级跳板（`.c` inline asm，Mach-O 符号名 `_start_cpu`/`_const_boot_args`）、`kvtophys`/`ml_static_vtop` 换算与 `CpuDataEntries` 读取、以及 `ml_processor_register` 调用点 → 属于 XNU 树内最小 RAPHAEL 适配（走 `tools/xnu-tree` 在 pin 上提交并用 `export` 生成 `kernel/patches/xnu-11215.81.4/...` 新补丁，不手改仓库里不存在的 XNU 源树）加外部 bringup/SMP glue（若放 `drivers/board/raphael/bringup`，其 `module.json` 已依赖 `soc/sm8150/cpu`，依赖方向合法；也可由主控裁决独立 SMP glue 模块归属）。
  - **从核 ADT `state`**：启动成功后 `IOCPU`/平台状态上报可后续再对齐，不为了“看起来 running”提前把 ADT `cpu1..7` 的 `"state"` 改成 `"running"`——因为 `ml_is_boot_cpu`（`machine_routines.c:1064`）把任何 `"state"=="running"` 的节点都当作 boot CPU，若在 `ml_parse_cpu_topology` 里有多个 `"running"` 会在 `:1271` `assert(topology_info.boot_cpu == NULL)` 失败。**这是重要坑：从核 ADT `state` 在 `ml_parse_cpu_topology` 阶段必须保持 `"waiting"`，不能改成 `"running"`！**
- **不改 `daily` 默认路径直到单变量验证通过**：
  - 不新增自定义 boot-arg/NVRAM key（`AGENTS.md` 规则 3）；**直接复用 XNU 原生 `cpus=` boot-arg** 做单变量阶梯（`machine_routines.c:1131,1177`）：
    - `cpus=1`：拓扑只含 boot CPU（`num_cpus=1`），即便接线代码在镜像里，也会因 `ml_processor_register`/`ml_get_cpu_count()` 只看到 1 核而不启动从核（用于对照基线）。
    - `cpus=2`：`num_cpus=2`，只注册并启动 `cpu1` 一颗从核（`cpu1` 在 `/cpus` 第 2 个位置且 `cpus=2` 上限下被保留，模型测试已覆盖 `cpus=2` 选中 `(0,1)`）→ 先验证 1 颗从核打通。
    - 默认（不传 `cpus`）或 `cpus=8`：`num_cpus=8`，8 核启动。
    - 注意 `cpus` 与 `cpumask` 互斥（同给会 panic，`machine_routines.c:1136-1138` + `arm_init.c:637-640`）。单变量验证放在 `debug`/RAM-only profile 中进行，验证通过前不把接线设为 `daily` 默认开启路径；若采用编译期 `profile`/模块链接隔离，按仓库模块契约执行，不放宽 `daily` 校验。
- **验证分层**：
  - L0/L1：本卡 Python 模型测试随 `tests/test_*.py` 自动进入 `./tools/check`（`tools/lib/test_runner.py` 按 `tests/test_*.py` 模块隔离运行）；实施卡新增的 portable C 测试进 `module.json` `tests` 与对应 `kernel/subsystems/cpu/manifest.toml` `host_tests`。
  - L2：未来 XNU 补丁通过 `tools/xnu-tree verify`（本卡严禁运行，由实施卡在合规 worktree 执行）。
  - L3：macOS kernel CI 编译链接（重点验证 naked inline asm、`_start_cpu`/`_const_boot_args` 符号链接、`module.json` 后缀约束与 `RAPHAEL.unavailable.exports` 无新增冲突）。
  - L5：真机 RAM-only 冒烟（经 `tools/device` 全局锁，遵循 `PRE-MORTEM.md` retry 流程），以 8 核 online（`real_ncpus`、`ml_cpu_up_processors`、`processor->processor_online` 日志/观测）与 IPI 收发为判据；未通过 L5 不宣称 M1 Gate 通过。

---

## 6. 模型测试与变异负例说明（`tests/test_psci_smp_wiring_model.py`）

- **纯标准库 `unittest`**，零文件 I/O（不读私有 ADT、不读 `/tmp`、不联网），运行时间毫秒级。顶部常量逐条注释 pinned 文件+行号或本仓文件+行号。
- **双实现互验对（4 组独立算法结构）**：
  1. **PSCI function ID 与 `CPU_ON` 参数封包**：闭式位运算编码（含 32 位 `0x84000003` 与 64 位 `0xC4000003` bit30 差异、`VERSION/SYSTEM_OFF/SYSTEM_RESET`）vs 位域字典逐项权重相加参考模型；`CPU_ON` 闭式元组 `(x0,x1,x2,x3)`（`(index << 8) & 0xFF00` 公式算 `target_cpu`）vs 显式 `x0..x7` 寄存器数组/小端字节帧逐槽填充与逐字节读回参考模型（`x1` 直接查 `SM8150_CPU_MPIDRS` 表而非公式），并校验 `x4..x7 == 0`、从核入口 `x0 == context_id`（不等于 `entry_pa`）。
  2. **ADT `reg` 字节 → `phys_id` → `target_cpu` / `ml_get_cpu_number`**：显式小端逐字节移位累加循环（支持 4/8 字节宽，拒绝其他宽）vs `int.from_bytes(..., "little")` 闭式读；`phys_id` 掩码匹配用逐元素循环（`machine_routines.c:1383-1394` 忠实移植，返回 `-1`）vs `tuple.index` 闭式查找；对 `cpu0..7` 固定 4 字节常量（含 `cpu1` `(0x00,0x01,0x00,0x00)`）以及 AFF0/AFF1 位域边界（`0xFF`、`0xFF00`、`0xFFFF`、bit31/`0xFF000000` 高位、`0x1`/`0x101`/`0x800` 非匹配值）断言一致。
  3. **`ml_parse_cpu_topology` 的 `cpus`/`cpumask`/`state`**：忠实逐步循环（含 `cpu_boot_arg-1` 预留槽、`cpumask` 右移逐位消费、break/continue、`cpu_config_correct`）vs 闭式切片组合公式（`pre[:max(0,cap-1)] + [bpos] + post` 再 `[:cap]`），对 `cpus in {None,1,2,3,4,8,9}` × `cpumask in {None,0xFF,0x81,0x01,0x00,0xF0,0x80}` 矩阵及非 0 位 boot CPU（`running` 在第 5 子节点，`cpus=3` 选中 `(0,1,5)`）互验；单独断言 `"waiting"` 不减少默认 `num_cpus=8`、`cpus=0` 返回 0 核。
  4. **`CpuDataEntries` 槽位寻址与栈顶**：`slot*16 + 0` 闭式偏移 + `struct.unpack_from` vs 手动游标步进 16 字节记录（`paddr` 在 0、`vaddr` 在 8）+ 逐字节 `uint64` 读回参考模型互验，越界槽 `-1/8/99` 双模型都拒绝；`start_cpu` 读取 `excepstack_top`/`intstack_top` 并设 `SP_EL1`/`SP_EL0` 的模型校验非空且 16 字节对齐。
- **变异负例（5 个测试方法，均在固定输入点无条件断言差异/异常）**：
  - `test_mutation_a_big_endian_adt_reg_byte_order_caught`：把 `cpu1` 字节 `00 01 00 00` 按大端读成 `0x00010000`（掩码后变 `0`），断言 `target_cpu` 与正确值不等，且 `ml_get_cpu_number` 错解为逻辑 `0`（boot CPU）而非 `1`；`test_mutation_a2_raw_cpu_index_or_aff0_only_target_caught` 另把 `target_cpu` 错传成逻辑索引 `1`，断言与 `0x100` 不等且不在 MPIDR 表中。
  - `test_mutation_b_kva_passed_unconverted_as_entry_pa_caught`：把未转换的 KVA 直接当 `entry_pa` 传入（因打包层只查 4 字节对齐/非零，KVA 能混过打包层），断言 SMC `x2` 与正确 PA 不等、不在物理 RAM 窗口 `[physBase, physBase+memSize)` 内，且小端寄存器帧在 `SMC_X2_OFFSET` 处读回值不同；另断言 `2^64` 越界和非 4 字节对齐值抛 `ValueError`。
  - `test_mutation_c_context_shifted_into_entry_slot_and_unaligned_stack_caught`：把 `context_id` 错塞进 `x2`（`entry_pa` 槽）并把 `x3` 置 0，断言 SMC 槽值、`x0` 入口拿到的 `context_id` 以及字节帧 `X2/X3` 偏移读回值均与正确模型不等；`context_id+2` 当 `entry_pa` 抛 `ValueError`；8 字节对齐但非 16 字节对齐的栈顶（`top-8`）被宽松 8 字节检查误判合法而严格 16 字节检查抛 `ValueError`（`assertNotEqual` 两种判定结果）。
  - `test_mutation_d_has_cluster_assumption_hides_broken_aff0_match`：错误假设 `reset_vector` 用 `0xFFFF` 掩码能匹配到 `1`，而当前无 `HAS_CLUSTER` 实际掩码为 `0xFF` 匹配到错误的 slot `0`（cpu0 `cpu_data`），断言两者不等。
- 测试头部与函数注释同时写明它能抓的缺陷（字节序误读、把 `0x100` 当 AFF0 或把索引当 MPIDR、KVA 未转 PA、参数槽位错位、`context_id` 多核共享、SP 未 16 字节对齐、`reset_vector` AFF0 掩码误用、`cpus`/`cpumask` 逻辑误解）。
