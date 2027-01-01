# UFS 根挂载上电时钟 / GDSC / 复位序列主机取证与模型分析（T-M1-PRE-06）

> 纯主机只读取证与顺序/依赖模型任务。本卡**未修改任何驱动源码、补丁、`board.toml`、storage `manifest.toml` 或任务卡状态**，未触碰手机、GIC/队列或 `tools/xnu-tree`，所有结论均来自本分支源码与固定版本（pinned）参考源码的静态核对；无证据的硬件状态一律标为 **open-item**，不臆造 GDSC/时钟行为。

## 0. 固定参考版本与引用约定

| 来源 | 固定版本 / 位置 | 说明 |
| --- | --- | --- |
| 本仓代码 | 基线 commit `8e49b0f1f415bc92b9215d0053a451a7a52321e6`（分支 `feat/T-M1-PRE-06`，已含 `T-M2-20` 的 `CAP_64AS`/`dma_free`） | 下文所有本仓行号均以该基线实际文件为准 |
| pinned mainline Linux | `pins/linux-reference.toml:121-126` `[mainline]`：`torvalds/linux` tag `v6.12`，commit `adc218676eef25575469234709c2d87185ca223a` | UFS 核心驱动在 v6.12 已移动到 **`drivers/ufs/core/ufshcd.c`**（`pins/linux-reference.toml:199`）；任务卡示例路径 `drivers/ufs/host/ufshcd.c` 在该固定 commit 不存在，本报告统一引用 `drivers/ufs/core/ufshcd.c` |
| pinned raphael 厂商 DTS | `pins/linux-reference.toml:235-239` `[raphael-dts]`：`LineageOS/android_kernel_xiaomi_sm8150` commit `59220a048d04516e7fe1dfc094507930166a1e60` | 用于交叉核对 raphael 板级 UFS 供电 phandle 与使能状态（label 为 `ufshc_mem`/`ufsphy_mem`），主控制器/PHY DT 属性仍以 mainline `sm8150.dtsi` 为准 |
| pinned XNU | `pins/xnu.toml:19` 的 `xnu` commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`（`xnu-11215.81.4`） | 只读 `git show` 核对 `IOMallocContiguous`/`IOFreeContiguous`/`ml_io_map`/`delay`；XNU 路径如 `osfmk/kern/clock.c:1632-1636` |
| 时钟宏头文件 | `include/dt-bindings/clock/qcom,gcc-sm8150.h`（GCC clock/reset/GDSC id）与 `include/dt-bindings/clock/qcom,rpmh.h`（`RPMH_CXO_CLK` id） | mainline `sm8150.dtsi:15` include 的是 `qcom,gcc-sm8150.h`（任务卡举例的 `qcom,sm8150.h` 不是 GCC UFS 时钟宏所在头文件） |

**行号引用格式约定**：Linux/DT 文件一律写纯文本 `<path>:<行号>`（例如 `arch/arm64/boot/dts/qcom/sm8150.dtsi:2066`），**不使用任何 `linux:` pin 前缀**（带前缀写法仅属于 `board.toml` `[*.sources]` 的 schema 编码，见 `tools/check:55-58,1136-1151`）。拉取到本机临时目录的文件路径统一以 `<linux-tmp>` 表示，临时目录用后已删除。

---

## 1. 本仓 UFS 初始化真实调用序列（代码现状）

### 1.1 从 XNU 入口到 UFS 后端的完整调用链

1. **早期 bringup（不碰 UFS）**：补丁 `core/0001` 在 `arm_init` 中（`arm_vm_init()`/timebase 之后）调用 `raphael_kernel_bringup(args)`（`kernel/patches/xnu-11215.81.4/core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch:16,425,494-496`）。
   - `raphael_kernel_bringup` 绑定 `ml_io_map`、`delay()`（包装为 `xnu_delay_us`）与 SMC PSCI 回调后调用 `raphael_bringup_init`（`drivers/board/raphael/bringup/src/raphael_xnu_glue.c:45-64`）。
   - `raphael_bringup_init` 映射 GCC（`0x100000`/`0x1f0000`）、RPMh RSC、cmd-db、SPMI arbiter 窗口（`drivers/board/raphael/bringup/src/raphael_bringup.c:197-241`），绑定并执行 `sm8150_clock_rpmh_init(&bringup_state.clock_backend)`（`drivers/board/raphael/bringup/src/raphael_bringup.c:254-264`）——这一步初始化了全局 `clock_state.initialized`（后续 `sm8150_clock_enable` 的前置条件，`drivers/soc/sm8150/clock-rpmh/src/sm8150_clock_rpmh.c:837-839`）。随后做平台/PMIC/CPU/看门狗初始化（同文件 `:283-337`）。**该函数内没有任何 UFS 初始化或 UFS clock vote 调用**（全文件无 UFS 引用）。
2. **根挂载入口（`bsd_init`）**：内置 HFS+ 由 `core/0002` 在 `vfsinit()` 后注册；`core/0003` 在 `bsd_init` 的 `inittodr(0)` 之后调用 `raphael_kernel_mount_root()`，非零返回直接 `panic`（`kernel/patches/xnu-11215.81.4/core/0003-bind-read-only-ufs-root-to-hfs-mount.patch:297-321`）；`core/0004` 在 UFS root mount 之前启动 USB glue（`kernel/patches/xnu-11215.81.4/core/0004-start-usb-glue-before-root-mount.patch:25,47`）。
3. **XNU glue 实际选择的是读写根路径**：`raphael_kernel_mount_root()`（`drivers/soc/sm8150/ufs/src/sm8150_ufs_xnu_glue.c:231-252`）填好 `sm8150_ufs_root_ops`（含 `dma_alloc`/`dma_free`/MMIO/delay/reset/mount 回调）后，在 **`:251` 调用 `sm8150_ufs_root_mount_read_write(&ops)`**，而不是只读的 `sm8150_ufs_root_mount()`。只读接口 `sm8150_ufs_root_mount()`（`drivers/soc/sm8150/ufs/src/sm8150_ufs_root.c:221-224`）和 `sm8150_ufs_mount_root_read_only()`（`drivers/soc/sm8150/ufs/src/sm8150_ufs.c:527-554`）在当前代码中存在且可用，但未被 XNU 入口调用。

### 1.2 `root_mount_internal` 顶层顺序（含返回码）

入口 `root_mount_internal(ops, read_write)`（`drivers/soc/sm8150/ufs/src/sm8150_ufs_root.c:140-219`）的实际顺序如下：

| 步骤 | 代码位置 | 实际动作与校验 | 失败行为 / 返回码 |
| --- | --- | --- | --- |
| 0. 幂等与状态复位 | `sm8150_ufs_root.c:149-152` → `:32-41` | 若 `root_state.mounted != 0` 且模式匹配直接返回 0（`:149-151`）；否则 `root_reset_state()` 清 portable core/backend 状态与写锁（仅清零，不释放 DMA） | — |
| 1. `ops` 回调非空校验 | `sm8150_ufs_root.c:153-161` | 要求 `map_mmio`/`delay_us`/`reset_core`/`dma_alloc`/`dma_free`/`dma_flush`/`dma_invalidate`/`ctrl_read`/`ctrl_write`/`phy_read`/`phy_write`/`mount_hfs_root` 全部非 NULL（`dma_free` 检查在 `:155`） | 返回 **1** |
| 2. MMIO 窗口映射 `root_map` | `sm8150_ufs_root.c:163-171` → `:48-59` | 依次 `root_map`：控制器 `SM8150_UFS_CONTROLLER_BASE = 0x1d84000` 大小 `0x2500`（`:163-164`；宏在 `drivers/soc/sm8150/ufs/include/sm8150_ufs.h:73`）、PHY `0x1d87000` 大小 `0x1000`（`:165`）、GCC `SM8150_CLOCK_GCC_BASE = 0x100000` 大小 `0x1f0000`（`:166`；`drivers/soc/sm8150/clock-rpmh/include/sm8150_clock_rpmh.h:41-42`）。XNU 回调 `xnu_map_mmio` 调 `ml_io_map(phys, size)`（`drivers/soc/sm8150/ufs/src/sm8150_ufs_xnu_glue.c:47-71`；pinned `osfmk/arm64/machine_routines.c:1788-1794` `io_map(..., VM_WIMG_IO, ...)`），并把基址**副作用写入** `xnu_state.controller/phy/gcc`（`sm8150_ufs_xnu_glue.c:63-69`） | `map_mmio` 非 0 或返回 NULL → `root_map` 返回 1 → 顶层返回 **1** |
| 3. 时钟准备 `sm8150_ufs_prepare_clocks` | `sm8150_ufs_root.c:173-175` → `drivers/soc/sm8150/ufs/src/sm8150_ufs.c:211-224` | 按固定数组 `ufs_clock_sequence`（`sm8150_ufs.c:53-63`，注释 `:48-52` 写明顺序来自 `sm8150.dtsi:2082-2101`）顺序调用 `sm8150_clock_enable()` 共 **9 个**时钟；任一失败立即返回 `SM8150_UFS_ERR_CLOCK`，**不回滚已 enable 的前序时钟** | 返回 **2** |
| 4. 组装 `root_state.hw` | `sm8150_ufs_root.c:176-189` | 设置 `controller_size`/`phy_size`/`delay_us`/`reset_core`/`dma_alloc`/`dma_free`/`dma_flush`/`dma_invalidate`/读写回调；**`:181` 硬编码 `root_state.hw.power_on = NULL`** | — |
| 5. `sm8150_ufs_init(&backend)` | `sm8150_ufs_root.c:191-202` → `drivers/soc/sm8150/ufs/src/sm8150_ufs.c:176-204` | 重置 `ufs_state` → 校验 `board_geometry`（`sm8150_ufs.c:29-37`、`:112-150`）→ 校验 `board_controller_config`（`:39-46`、`:152-174`，检查非零、lane 非零、窗口末字节 `<= UINT32_MAX`，不检查与某固定值相等）→ 要求 `controller_init`/`read_sectors`/`mount_hfsplus_root` 非空（`:193-197`）→ 调 `backend.controller_init` 一次（`:198`），即 `root_controller_init`（`sm8150_ufs_root.c:61-79`） | 任一步失败 → `root_reset_state()` → 返回 **3**（`sm8150_ufs_root.c:199-202`；backend init 失败映射 `SM8150_UFS_ERR_CONTROLLER`，`sm8150_ufs.c:198-200`） |
| 5a. `root_controller_init` 内可写标志 | `sm8150_ufs_root.c:72-77` | 当 `write_mode != 0`（当前 XNU 入口为真）且 backend init 成功，立即调用 `sm8150_ufs_backend_set_writable(..., true)`（`drivers/soc/sm8150/ufs/src/sm8150_ufs_backend.c:1087-1102`）置 `state->writable = 1` | 失败则 `sm8150_ufs_backend_deinit`（仅清状态）并返回 1 → 顶层返回 **3** |
| 6. 解锁根写（仅 RW 路径） | `sm8150_ufs_root.c:203-209` → `sm8150_ufs.c:438-460` | `read_write` 为真时 `sm8150_ufs_unlock_root_writes()`：再次校验 geometry、白名单 `board_geometry.root_partition == SM8150_UFS_WRITE_WHITELIST_PARTITION`（`"userdata"`）与 `root_fs == "hfsplus"`，以及 `write_sectors`/`flush` 回调非空，然后置 `ufs_state.write_unlocked = true`（`sm8150_ufs.c:458`） | 失败 → `root_reset_state()`（不释放 DMA）→ 返回 **3** |
| 7. 挂载 HFS+ 根 | `sm8150_ufs_root.c:210-215` → `sm8150_ufs.c:556-586`（RO 路径为 `:527-554`） | RW 调 `sm8150_ufs_mount_root_read_write()`（`read_only = false`），RO 调 `sm8150_ufs_mount_root_read_only()`（`read_only = true`）→ `root_mount_hfsplus_root`（`sm8150_ufs_root.c:114-138`，复核 `hfsplus` 字符串/LBA/扇区大小与 `read_only` 预期一致）→ `xnu_mount_hfs_root`（`sm8150_ufs_xnu_glue.c:222-229`）→ `raphael_xnu_mount_hfs_root` | 失败 → `root_reset_state()`（`initialized=0`、写锁关闭，但不调用 `dma_free`）→ 返回 **4** |
| 8. 成功标记 | `sm8150_ufs_root.c:216-218` | 置 `root_state.initialized = 1`、`mounted = 1`，返回 **0** | — |

> **说明（mapped 局部变量与 `xnu_state` 副作用耦合）**：`root_mount_internal` 里 `controller/phy/gcc` 三个局部指针在 `:169-171` 被 `(void)` 丢弃，后续所有 MMIO 实际经由 `xnu_ctrl_read`/`xnu_ctrl_write`/`xnu_phy_*`/`xnu_reset_core` 读取 `xnu_state` 中的指针（`sm8150_ufs_xnu_glue.c:90,166-220`）。`xnu_state` 由 `xnu_map_mmio` 按物理基址匹配写入（`sm8150_ufs_xnu_glue.c:63-69`），因此在当前 XNU 组合下能工作，但若换成不回写 `xnu_state` 的自定义 `map_mmio` 实现，`root_map` 成功而 `ctrl_read` 会失败。

### 1.3 `sm8150_ufs_backend_init` 逐步硬件序列（精确到寄存器与常量出处）

函数入口：`drivers/soc/sm8150/ufs/src/sm8150_ufs_backend.c:604-719`。所有偏移/位/宏定义在 `drivers/soc/sm8150/ufs/include/sm8150_ufs_backend.h:76-205`。

1. **参数与窗口大小校验**（`sm8150_ufs_backend.c:614-627`）：
   - `state == NULL` 或 `hw == NULL` 或 `hw->controller_size < SM8150_UFS_CONTROLLER_SIZE (0x2500)` 或 `hw->phy_size < SM8150_UFS_PHY_SIZE (0x1000)`，或 `delay_us`/`reset_core`/`dma_alloc`/`dma_free`（`:622`）/`dma_flush`/`dma_invalidate`/`ctrl_read`/`ctrl_write`/`phy_read`/`phy_write` 任一为空 → 返回 `SM8150_UFS_BACKEND_ERR_INVALID_ARGUMENT`。
   - 之后 `state->dma_size = SM8150_UFS_DMA_SIZE = 0x42000`（`:629`，`:195`；布局注释 `backend.h:181-189`：UTRL 在 `0x0`、UTMRL 在 `0x400`、UCD slot 0 在 `0x1000`、bounce 在 `0x2000`）。
   - 每次 MMIO 读写内部还有 `offset & 3 == 0` 且 `offset + 4 <= window_size` 边界检查（`ufs_ctrl_read`/`write` `sm8150_ufs_backend.c:76-103`，`ufs_phy_read`/`write` `:105-131`）。
2. **可选 `power_on` 回调**（`sm8150_ufs_backend.c:631-634`）：代码支持 `if (state->hw.power_on != NULL && state->hw.power_on(ctx, true) != 0) return ERR_RESET;`；**但在真实根挂载路径 `power_on` 被 `sm8150_ufs_root.c:181` 写死为 `NULL`，此分支从不执行**。`struct sm8150_ufs_root_ops`（`drivers/soc/sm8150/ufs/include/sm8150_ufs_root.h:28-47`）也没有 `power_on` 字段，外部无法通过 `root_mount` 注入。
3. **核心复位 `ufs_reset_sequence`**（`sm8150_ufs_backend.c:635-638` → `:366-385`）：
   - `hw.reset_core(ctx, true)`（断言复位）→ XNU glue `xnu_reset_core`（`sm8150_ufs_xnu_glue.c:83-104`）对 **GCC 偏移 `0x77000`（`SM8150_UFS_RESET_REGISTER`，`backend.h:77`）bit `0x1`（`SM8150_UFS_RESET_MASK`，`backend.h:78`）** 做读-改-写并读回确认。来源：`drivers/clk/qcom/gcc-sm8150.c:3716`（`[GCC_UFS_PHY_BCR] = { 0x77000 }`）、`include/dt-bindings/clock/qcom,gcc-sm8150.h:238`（`GCC_UFS_PHY_BCR` 宏 = 25）、`drivers/clk/qcom/reset.c:25-42`（RMW + 读回）。注意物理地址 = GCC 基址 `0x100000` + 偏移 `0x77000`（GCC `reg` 为 `0x100000`/`0x1f0000`，`arch/arm64/boot/dts/qcom/sm8150.dtsi:905-907`）。
   - `delay_us(200)`（`SM8150_UFS_QMP_RESET_ASSERT_DELAY_US`，`backend.h:164`；来源 `drivers/ufs/host/ufs-qcom.c:311-316` `usleep_range(200, 210)`，注释说明硬件至少需 3–4 个 32.768 kHz 周期约 125 µs）。
   - `hw.reset_core(ctx, false)`（释放复位）→ `delay_us(1000)`（`SM8150_UFS_QMP_RESET_DEASSERT_DELAY_US`，`backend.h:165`；来源 `ufs-qcom.c:325` `usleep_range(1000, 1100)`）。
   - 失败返回 `SM8150_UFS_BACKEND_ERR_RESET` 或 `ERR_DELAY`（此时未分配 DMA，无需 `dma_free`）。
4. **QMP UFS PHY 初始化 `ufs_phy_init_sequence`**（`sm8150_ufs_backend.c:639-642` → `:219-364`）：

   PHY 基址为 `0x1d87000`（窗口 `0x1000`）。块偏移宏（`backend.h:138-143`，对应 `drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1053-1060` `qmp_ufs_offsets`）：SERDES `0x0`、PCS `0xc00`、TX lane0 `0x400`、RX lane0 `0x600`、TX lane1 `0x800`、RX lane1 `0xa00`（lane1 写同一组 TX/RX 表，对应 `phy-qcom-qmp-ufs.c:1533-1545` `qmp_ufs_lanes_init`）。

   - **(a) PCS 掉电保护**（`sm8150_ufs_backend.c:226-232`）：`PCS(0xc00) + PCS_POWER_DOWN_CONTROL(0x04)`（`backend.h:139,145`）RMW 置 `SW_PWRDN_MASK = 0x1`（`backend.h:149`）。来源：`drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1616`（`qmp_ufs_com_init` 中 `qphy_setbits(... SW_PWRDN)`）、寄存器偏移见 `drivers/phy/qualcomm/phy-qcom-qmp-pcs-ufs-v4.h:9-30`。
   - **(b) 基础与 HS-G4 overlay 表写入**（`sm8150_ufs_backend.c:235-304`，通过 `ufs_phy_write_table` `:202-217` 逐项写 32-bit 值，顺序 serdes → tx/rx lane0 → tx/rx lane1 → pcs → HS-G4 tx/rx/pcs overlay，与 Linux `qmp_ufs_init_registers` `drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1581-1598` 顺序一致）：

     | 表名（`sm8150_ufs_backend.h` 数组/行号） | 写入块基址 | 条数 | `{寄存器偏移, 写入值}`（全部偏移相对块基址，十六进制） | 上游来源（`phy-qcom-qmp-ufs.c`） |
     | --- | --- | --- | --- | --- |
     | `sm8150_ufs_qmp_serdes`（`backend.h:212-222`） | `0x000` | 24 | `094:d9, 158:11, 15c:00, 0a4:01, 10c:02, 058:0f, 124:00, 1bc:11, 0bc:82, 074:06, 07c:16, 084:36, 0ac:ff, 0b0:0c, 1ac:ac, 1b0:1e, 0c4:98, 078:06, 080:16, 088:36, 0b4:32, 0b8:0f, 1b4:dd, 1b8:23` | `drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:460-485` |
     | `sm8150_ufs_qmp_tx`（`backend.h:223-227`） | `0x400`（lane1 用 `0x800`） | 6 | `0d8:06, 0dc:03, 0e0:01, 0e4:00, 084:05, 0b8:0c` | `drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:491-498` |
     | `sm8150_ufs_qmp_rx`（`backend.h:232-246`） | `0x600`（lane1 用 `0xa00`） | 34 | `120:24, 11c:0f, 124:1e, 128:18, 030:0a, 034:4b, 044:f1, 03c:80, 048:80, 008:0c, 014:04, 080:1b, 0ec:06, 0f0:04, 0f4:1d, 114:00, 100:10, 0f8:c0, 0fc:00, 170:36, 174:36, 178:f6, 17c:3b, 180:3d, 184:e0, 188:c8, 18c:c8, 190:3b, 194:b1, 198:e0, 19c:c8, 1a0:c8, 1a4:3b, 1a8:b1` | `drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:504-539` |
     | `sm8150_ufs_qmp_pcs`（`backend.h:256-261`） | `0xc00` | 7 | `158:6d, 030:0a, 038:02, 1d8:43, 124:1f, 150:ff, 1e0:02` | `drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:560-568` |
     | `sm8150_ufs_qmp_hs_g4_tx`（`backend.h:228-231`） | `0x400` / `0x800` | 1 | `084:75` | `drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:500-502` |
     | `sm8150_ufs_qmp_hs_g4_rx`（`backend.h:247-255`） | `0x600` / `0xa00` | 16 | `034:5a, 048:81, 008:0e, 080:6f, 100:20, 0f8:80, 0fc:01, 170:3f, 174:ff, 178:ff, 17c:7f, 180:6c, 184:6d, 188:6d, 18c:ed, 194:3c` | `drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:541-558` |
     | `sm8150_ufs_qmp_hs_g4_pcs`（`backend.h:262-265`） | `0xc00` | 2 | `030:10, 060:0a` | `drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:570-573` |

     HS-G4 overlay 来源是 `sm8150_ufsphy_cfg` 的 `max_supported_gear = UFS_HS_G4`（`drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1281,1297-1305`），本仓无条件写入 HS-G4 overlay（注释 `sm8150_ufs_backend.c:272`）。**未写** HS-B serdes 覆盖表（`tbls_hs_b`，`phy-qcom-qmp-ufs.c:1293-1296`）和 `QPHY_V4_PCS_UFS_TIMER_20US_*` 等其他配置表中的额外项——sm8150 对应 `tbls`/`tbls_hs_overlay[0]` 已核对一致，`.tbls_hs_b` 仅在 `mode == PHY_MODE_UFS_HS_B` 时由 Linux 使用（`phy-qcom-qmp-ufs.c:1596-1597`），本仓未做 `phy_set_mode` 调用。
   - **(c) 释放 PHY soft reset**（`sm8150_ufs_backend.c:307-322`）：`VENDOR_CFG1`（偏移 `0xdc`，`backend.h:98`；`REG_UFS_CFG1` 见 `drivers/ufs/host/ufs-qcom.h:37`）RMW **清零** `SM8150_UFS_BIT_UFS_PHY_SOFT_RESET = 0x2`（`backend.h:111`；`UFS_PHY_SOFT_RESET` 定义在 `drivers/ufs/host/ufs-qcom.h:87` `BIT(1)`），随后 dummy read（`sm8150_ufs_backend.c:312-318`）+ `delay_us(1000)`。对应 `ufs_qcom_deassert_reset`（`drivers/ufs/host/ufs-qcom.h:160-169` RMW 清位+读回）与复位释放后 1 ms 稳定等待（`drivers/ufs/host/ufs-qcom.c:987-998` `usleep_range(1000,1100)`）。**注意：前面没有先断言 `UFS_PHY_SOFT_RESET`**（Linux `ufs_qcom_reset_assert` 会先置位该 bit 1，`drivers/ufs/host/ufs-qcom.h:149-158`，并 `usleep_range(1000,1100)` `drivers/ufs/host/ufs-qcom.c:980-982`）。
   - **(d) PCS 启动与 PCS_READY 轮询**（`sm8150_ufs_backend.c:325-363`）：
     - `PCS + PCS_SW_RESET_OFFSET(0x08)`（`backend.h:146`）RMW 清 `SW_RESET_MASK = 0x1`（`backend.h:148`）（`:325-331`）。
     - `PCS + PCS_START_OFFSET(0x00)`（`backend.h:144`）RMW 置 `SERDES_START_MASK = 0x1`（`backend.h:150`）（`:332-338`）。
     - 循环 `attempt < SM8150_UFS_QMP_READY_POLL_COUNT`（派生宏 `backend.h:178-179` = `10000/200 = 50`，来自 `SM8150_UFS_QMP_READY_TIMEOUT_US = 10000` 与 `SM8150_UFS_QMP_POLL_INTERVAL_US = 200`，`backend.h:166-167`）：读 `PCS + PCS_READY_STATUS_OFFSET(0x180)`（`backend.h:147`）判 `PCS_READY_MASK = 0x1`（`backend.h:151`），满足立即返回 OK，否则 `delay_us(200)`；50 次未就绪返回 `SM8150_UFS_BACKEND_ERR_TIMEOUT`（`:362`）。来源：`drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:35-38,1700-1708`（`PHY_INIT_COMPLETE_TIMEOUT = 10000`、`readl_poll_timeout` 间隔 200 µs）。QMP v4 `sm8150_ufsphy_cfg` 未设置 `no_pcs_sw_reset`（`phy-qcom-qmp-ufs.c:1277-1309` 无该字段，零初始化），因此写 PCS `SW_RESET` 与 Linux `!cfg->no_pcs_sw_reset` 分支一致。

   **PHY 电源/时钟前置缺口**：Linux 的 QMP `power_on` 入口 `qmp_ufs_enable`（`drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1741-1754`，在 `qcom_qmp_ufs_phy_ops` 中注册为 `.power_on`，`:1782-1784`；`phy_ops` 无 `.init`）先调 `qmp_ufs_init` → `qmp_ufs_com_init`（`phy-qcom-qmp-ufs.c:1600-1624`）执行 **`regulator_bulk_enable("vdda-phy", "vdda-pll")`（`:1049-1050,1306-1307,1606`）与 `clk_bulk_prepare_enable`（`:1612`，通过 `devm_clk_bulk_get_all` 获取 `:1810` 的 PHY `clocks`：`ref`/`ref_aux`/`qref`）**，然后才 `SW_PWRDN` 和写表。本仓这两步都不在 `ufs_phy_init_sequence` 内。

5. **UniPro 模式选择 `ufs_select_unipro_mode`**（`sm8150_ufs_backend.c:643-646` → `:387-408`）：读 `VENDOR_HW_VERSION`（`0xe4`，`backend.h:99`），对 `VENDOR_CFG1` 置 `QUNIPRO_SEL = 0x1`（`backend.h:109`）；若 `(version >> 28) & 0xf >= 5`（`backend.h:135-136`）则对 `VENDOR_CFG0`（`0xd8`）清 `QUNIPRO_G4_SEL = 0x20`（`backend.h:110`）。与 `drivers/ufs/host/ufs-qcom.c:281-287` 完全一致（位定义 `drivers/ufs/host/ufs-qcom.h:82-91`）。
6. **`CAPABILITIES` / `VERSION` 读取与 `CAP_64AS` 门控**（`sm8150_ufs_backend.c:648-665`）：
   - 读 `CAPABILITIES`（偏移 `0x00`，`backend.h:79`）和 `VERSION`（`0x08`，`backend.h:80`），保存到 `state->capabilities`/`version`（`:655-656`）。
   - 计算 `nutrs = (cap & 0x1f) + 1`、`nutmrs = ((cap >> 16) & 0x7) + 1`（`MASK_TRANSFER_REQ_SLOTS`/`MASK_TASK_MGMT_SLOTS` `backend.h:114-115`；`include/ufs/ufshci.h:71,74`），检查 `nutrs <= 32`、`nutmrs <= 8` 且非 0（`MAX_TRANSFER_REQ_SLOTS`/`MAX_TASK_MGMT_SLOTS` `backend.h:118-119`），否则 `ERR_CONFIG`（`sm8150_ufs_backend.c:660-665`）。对应 Linux `ufshcd_hba_capabilities`（`drivers/ufs/core/ufshcd.c:2409-2421`）。
   - **`CAP_64AS` 不在这里判**：`CAP_64AS` 宏 `SM8150_UFS_CAP_64_ADDRESSING = 0x01000000`（bit 24，`backend.h:116-117`；`include/ufs/ufshci.h:77` `MASK_64_ADDRESSING_SUPPORT`）的 `<4G` 门控在 **DMA 分配之后、HCE 使能之前** 检查（见下步）。Linux 在 `ufshcd_init` 中先 `ufshcd_hba_capabilities`（`drivers/ufs/core/ufshcd.c:10412`），再 `ufshcd_set_dma_mask`（`drivers/ufs/core/ufshcd.c:10422` → `drivers/ufs/core/ufshcd.c:10310-10316`：`CAP_64AS` 置位尝试 64-bit DMA mask，否则 32-bit mask），最后 `ufshcd_memory_alloc`（`drivers/ufs/core/ufshcd.c:10429`）。本仓是“先 `dma_alloc` 再判 `CAP_64AS`，不符则 `dma_free`”，寄存器编程前完成门控的效果等价。
7. **`dma_alloc` 与地址/对齐/`CAP_64AS` 校验**（`sm8150_ufs_backend.c:667-694`）：
   - `dma_alloc(ctx, 0x42000, &dma_va, &dma_pa)`（`:667-668`）→ XNU glue `xnu_dma_alloc`（`sm8150_ufs_xnu_glue.c:106-145`）调用 `IOMallocContiguous(size, 0x400, &physical)`（`:119-120`）。pinned XNU `iokit/Kernel/IOLib.cpp:851-902` 在 `physicalAddress != NULL` 时使用 `physicalMask = 0xFFFFFFFF ^ alignMask`（`IOLib.cpp:873-877`）经 `IOBufferMemoryDescriptor::inTaskWithPhysicalMask` 分配（因此物理地址本就在 `<4 GiB` 内）；本仓 glue 又显式复查 `va`/`pa` 对齐与 `size - 1 <= 0xffffffff - physical`（`sm8150_ufs_xnu_glue.c:121-137`），失败自行 `IOFreeContiguous` 后返回非 0。
   - 若 backend 收到 `dma_alloc` 返回非 0、或 `dma_va == NULL`、或 `dma_pa == 0` → 直接返回 `ERR_DMA`，**不调用 `hw.dma_free`**（`sm8150_ufs_backend.c:667-671`）。
   - 对齐与溢出检查（`:672-677`）：`va % 0x400 != 0`、`pa % 0x400 != 0` 或 `pa > UINT64_MAX - dma_size` → 调一次 `hw.dma_free(ctx, dma_va, dma_size)`（`:675`）后返回 `ERR_DMA`（`UTRL_ALIGN = 0x400`，`backend.h:196`）。
   - **`CAP_64AS` `<4G` 门控**（`:678-683`）：当 `(state->capabilities & SM8150_UFS_CAP_64_ADDRESSING) == 0` 时要求 `dma_pa + dma_size - 1 <= UINT32_MAX`（最后字节可为 `0xFFFFFFFF`）；越界则 `dma_free` 一次并返回 `ERR_DMA`（`:681-682`）。当 `CAP_64AS = 1` 时允许 backend 接受高地址（但实际 `xnu_dma_alloc` 仍只给 `<4G` 物理内存）。
   - 清零整个 `0x42000` DMA 区并加编译器屏障（`:684-687`），首次 `dma_flush`（`:688-689` → `xnu_dma_sync` → `flush_dcache64(pa, size, 1)`，`sm8150_ufs_xnu_glue.c:156-164`）；flush 失败则 `dma_free` 一次、清空 `state->dma_va`/`dma_pa` 并返回 `ERR_DMA`（`sm8150_ufs_backend.c:689-694`）。
8. **`HCE` 使能 `ufs_hce_enable`**（`sm8150_ufs_backend.c:696-702` → `:410-465`）：
   - 外层 `for (attempt = 0; attempt <= SM8150_UFS_HCE_ENABLE_RETRIES (3); attempt++)`（`:416`）——最多 **4 次尝试**（首次 + 3 次重试），对应 Linux `retry_outer = 3`（`drivers/ufs/core/ufshcd.c:4825,4861-4863`）。
   - 每轮先读 `HCE`（偏移 `0x34`，`backend.h:84`）；若已为 1（`CONTROLLER_ENABLE` `backend.h:105`；`include/ufs/ufshci.h:232`），写 `HCE = CONTROLLER_DISABLE (0x0)`（`backend.h:106`；`ufshci.h:233`）并用 `ufs_poll_bits`（`sm8150_ufs_backend.c:176-200`）轮询 `HCE & 1 == 0`：间隔 `10` µs（`backend.h:155`）、次数 `HCE_DISABLE_POLL_COUNT = 1ms*1000/10 = 100`（`backend.h:156,170-172`；来源 `drivers/ufs/core/ufshcd.c:4792-4810` 中 `10, 1` 参数与 `:749` 掩码语义）。
   - 写 `HCE = 1`（`:439-440`）→ `delay_us(HCE_ENABLE_DELAY_US = 1000)`（`:444`，`backend.h:154`；来源 `drivers/ufs/core/ufshcd.c:4851` 与默认值 `.hba_enable_delay_us = 1000` `drivers/ufs/core/ufshcd.c:8953`；延迟目的见 `ufshcd.c:4842-4849` 注释 HCE 会经历 1→0→1 避免读到旧值）。
   - 内层 `for (inner = 0; inner <= SM8150_UFS_HCE_ENABLE_POLL_COUNT (50); inner++)`（`:448`）读 `HCE`，bit 0 为 1 即返回 OK，否则 `delay_us(1000)`（`HCE_ENABLE_POLL_INTERVAL_US` `backend.h:157`；来源 `drivers/ufs/core/ufshcd.c:4854-4867` 内层 50 次 `usleep_range(1000,1100)`）。
   - 全部失败返回 `ERR_CONTROLLER`（`:464`），由 `sm8150_ufs_backend_init:697-701` 调 `dma_free` 一次并清空 DMA 指针后向上返回。**与 Linux 差异**：Linux 在写 HCE 前后调用 `vops_hce_enable_notify` PRE/POST_CHANGE（`drivers/ufs/core/ufshcd.c:4836,4873`）并在成功后使能 UIC 中断（`ufshcd.c:4870-4871`）；本仓 `ufs_hce_enable` 不做这两个 notify，也不开中断（Qcom `hce_enable_notify PRE_CHANGE` 执行的 `power_up_sequence` 已被本仓提前在 `dma_alloc` 之前用 `:635-646` 的 reset+PHY+unipro 完成）。
9. **UIC 链路启动 `ufs_uic_link_startup`（`DME_LINK_STARTUP` 已实现且发送）**（`sm8150_ufs_backend.c:703-709` → `:467-535`）：
   - 用 `ufs_poll_bits` 等 `HCS`（`0x30`，`backend.h:83`）的 `UIC_COMMAND_READY = 0x8`（`backend.h:104`；`include/ufs/ufshci.h:213`）就绪，间隔 `SM8150_UFS_UIC_POLL_INTERVAL_US = 500` µs、次数 `SM8150_UFS_UIC_POLL_COUNT = 500*1000/500 = 1000`（`backend.h:160-161,173-174`；来源 `drivers/ufs/core/ufshcd.c:2464-2470` `500` µs 间隔、`uic_cmd_timeout` 默认 `500` ms `drivers/ufs/core/ufshcd.c:53-57`）。
   - 依次写 `UIC_ARG1`（`0x94`）=0、`UIC_ARG2`（`0x98`）=0、`UIC_ARG3`（`0x9c`）=0（`sm8150_ufs_backend.c:483-489`；偏移 `backend.h:94-96`）。
   - 写 `UIC_COMMAND`（`0x90`，`backend.h:93`）= `SM8150_UFS_UIC_OPCODE_DME_LINK_STARTUP = 0x16`（`:493-494`，`backend.h:112`；`include/ufs/ufshci.h:333` `UIC_CMD_DME_LINK_STARTUP`）。
   - 轮询 `IS`（`REG_IS = 0x20`，`backend.h:81`）直到 `IS_UIC_COMMAND_COMPL = 0x400`（`backend.h:108`；`include/ufs/ufshci.h:186`）置位，最多 1000 次、每次间隔 `500` µs；超时返回 `ERR_TIMEOUT`（`sm8150_ufs_backend.c:498-513`）。
   - 写回 `IS`（写 1 清已观察到的状态位，W1C ack，`:514-518`）→ 读 `UIC_ARG2` 检查 `UIC_RESULT_MASK = 0xff`（`backend.h:113`；`include/ufs/ufshci.h:355`）必须为 0，否则记录 `last_response` 并返回 `ERR_UIC`（`:519-526`）→ 读 `HCS` 检查 `DEVICE_PRESENT = 0x1`（`backend.h:101`；`include/ufs/ufshci.h:210`），未置位返回 `ERR_CONTROLLER`（`:527-533`）。失败由 `sm8150_ufs_backend_init:704-708` 执行 `dma_free` 一次并清 DMA 指针。
   - **与 Linux `ufshcd_link_startup`（`drivers/ufs/core/ufshcd.c:4968-5045`）对比缺失的步骤**（均影响真机首次 link 稳定性，列入缺口/提案，不写成已实现）：
     - 无 `DME_LINKSTARTUP_RETRIES`（`drivers/ufs/core/ufshcd.c:78` 值为 3）重试及失败时 `hba_enable` 复位重试（`ufshcd.c:4981-5008`），无设备未 active 时第二次 link startup（`ufshcd.c:4974-4979,5018-5022`）；本仓只发**一次** `DME_LINK_STARTUP`。
     - 无 `link_startup_notify` PRE_CHANGE（`ufshcd.c:4983`；Qcom 实现 `drivers/ufs/host/ufs-qcom.c:519-538` 做 `ufs_qcom_cfg_timers` 配置 `SYS1CLK_1US` 等定时器（`:462-510`，`REG_UFS_SYS1CLK_1US = 0xC0` 见 `drivers/ufs/host/ufs-qcom.h:29`，注释 `:471-475` 说明对 HCI v4+ 且开中断聚合时必须写）、`ufs_qcom_set_core_clk_ctrl`（`ufs-qcom.c:527,1217-1268` 经 UIC `DME_SET` 写 `DME_VS_CORE_CLK_CTRL` 与 `PA_VS_CORE_CLK_40NS_CYCLES`）和 `ufshcd_disable_host_tx_lcc`（`ufs-qcom.c:537` LCC 关闭））。本仓只有单一固定 `UIC_COMMAND` 写路径，没有通用 `DME_GET`/`DME_SET`/`DME_PEER_SET` 封装。
     - 无 POST_CHANGE link notify（`ufshcd.c:5035`）、无 `init_pwr_info`（`ufshcd.c:5024-5025` 注释明确：link startup 后链路处于 **PWM-G1、1-lane、SLOW-AUTO** 模式）、无清 UECPA 寄存器读（`ufshcd.c:5039-5040`）。
10. **`ufs_make_operational`：IE、UTRL/UTMRL 基址与 run/stop**（`sm8150_ufs_backend.c:710-716` → `:537-602`）：
    - 读 `IS` 并写回清状态（`:546-549`），写 **`IE`（偏移 `0x24`，`backend.h:82`）= `0`**（`:551`）——显式关闭全部控制器中断使能（注意此处是控制器第一次写 `IE`；`DME_LINK_STARTUP` 之前代码未写 `IE`，依靠复位默认值，且链路启动直接轮询 `IS` 而不依赖 `IE`）。
    - 写 `UTRLBA`（`0x50`）低 32 位和 `UTRLBA_H`（`0x54`）高 32 位 = `dma_pa + 0`（`:554-560`）；写 `UTMRLBA`（`0x70`）与 `UTMRLBA_H`（`0x74`）= `dma_pa + 0x400`（`:561-568`）。偏移 `backend.h:85-86,90-91`。
    - 单次读 `HCS`（`:572`）检查 `UTRL_READY(0x2) | UTMRL_READY(0x4) | UIC_COMMAND_READY(0x8)` = `0xE` 全部置位（`backend.h:102-104`；`include/ufs/ufshci.h:211-220` `UFSHCD_STATUS_READY`），否则返回 `ERR_CONTROLLER`（`:576-582`）——**单次读检查，无就绪轮询循环**。
    - 先写 `UTMRLRSR`（`0x80`）=1，再写 `UTRLRSR`（`0x60`）=1（`sm8150_ufs_backend.c:583-586`）——顺序与 Linux `ufshcd_enable_run_stop_reg`（`drivers/ufs/core/ufshcd.c:977-983`）一致。
    - **回读校验**：只回读 `UTRLBA` 与 `UTRLBA_H` 并与 `utrl_pa` 比较（`:588-599`），不一致返回 `ERR_CONTROLLER`；**`UTMRLBA`/`UTMRLBA_H` 写了但未回读校验**（Linux 也不单独回读校验，`ufshcd.c:4762-4770`）。
    - Linux 对应函数 `ufshcd_make_hba_operational`（`drivers/ufs/core/ufshcd.c:4748-4785`）在 link startup 末尾（`drivers/ufs/core/ufshcd.c:5041`）调用，顺序同样是写 UTRLBA/UTMRLBA L/H（`:4763-4770`）→ 检查 `UFSHCD_STATUS_READY`（`:4775-4776`，经 `ufshcd_get_lists_status` `drivers/ufs/core/ufshcd.c:877-880`）→ 开 run/stop（`:4777`）；区别是 Linux 在开头使能中断 `IE`（`:4754`）并配置中断聚合（`:4756-4760`），本仓明确 `IE=0` 纯轮询。
    - 上述全部成功后才执行 `state->initialized = 1u`（`sm8150_ufs_backend.c:717`）。任一步 `make_operational` 失败在 `:711-715` 调 `dma_free` 一次并清空 DMA 指针，`initialized` 保持 0。**T-M2-20 的 `<4G`/`dma_free` 契约在当前代码中成立**：对齐/溢出、`CAP_64AS`、首次 flush、HCE、UIC link startup、make operational 失败共 6 处 `dma_free` 调用（`:675,681,690,698,705,713`），均在寄存器描述符基址编程之前或失败返回前释放，且传回原 `va` 与原 `size = 0x42000`。注意 `sm8150_ufs_backend_deinit`（`:721-726`）只清零状态、不释放 DMA（头文件 `sm8150_ufs_backend.h:328` 明确声明此生命周期）。

11. **NOP / QUERY / 设备描述符 / `fDeviceInit` / gear 协商在根挂载路径哪里做？——答案：均未做**

    - **NOP OUT**：未实现（无 `UPIU_TRANSACTION_NOP_OUT = 0x00` 命令路径；宏见 `include/ufs/ufs.h:84`，Linux `ufshcd_verify_dev_init` 在 `drivers/ufs/core/ufshcd.c:5064-5085` 用 `DEV_CMD_TYPE_NOP` 验证设备，`NOP_OUT_TIMEOUT = 50` ms、`NOP_OUT_RETRIES = 10` 在 `drivers/ufs/core/ufshcd.c:59-61`）。根挂载路径完全没有 NOP。
    - **QUERY / 设备描述符 / 属性 / 标志**：未实现任何 QUERY UPIU（`UPIU_QUERY_OPCODE_READ_FLAG = 0x5`、`SET_FLAG = 0x6` 在 `include/ufs/ufs.h:443-444`；`QUERY_FLAG_IDN_FDEVICEINIT = 0x01` 在 `include/ufs/ufs.h:132`）。所有 `cmd_upiu` 都在 `sm8150_ufs_backend.c` 的三个 chunk 函数中硬编码构造，`lun = 0`、`task_tag = 0`（`cmd_upiu[2] = 0u`、`cmd_upiu[3] = 0u` 见 `:819-820`，字段偏移见 `include/uapi/scsi/scsi_bsg_ufs.h:70-73`）。
    - **`fDeviceInit` 轮询与超时来源**：本仓**无** `fDeviceInit` 设置或清除轮询。Linux 参考为 `ufshcd_complete_dev_init`（`drivers/ufs/core/ufshcd.c:4697-4734`）：先 `ufshcd_query_flag_retry` 发 `SET_FLAG` + `QUERY_FLAG_IDN_FDEVICEINIT`（`:4703-4704`），再循环 `READ_FLAG` 轮询直到 flag 清 0，总超时宏 `FDEVICEINIT_COMPL_TIMEOUT = 1500`（ms，`drivers/ufs/core/ufshcd.c:101-102`），每次间隔 `usleep_range(500, 1000)` µs（`drivers/ufs/core/ufshcd.c:4719`），超时未清返回 `-EBUSY`（`:4726-4731`）。在 Linux 初始化链中的位置：`ufshcd_async_scan`（`drivers/ufs/core/ufshcd.c:8902-8915` 由 `ufshcd_init` 的 `async_schedule` 调度 `:10588`）→ `ufshcd_probe_hba`（`:8835-8842`）→ `ufshcd_device_init`（`:8730`），其中顺序为 `link_startup`（`:8737`）→ `verify_dev_init` NOP OUT（`:8757`）→ `complete_dev_init` `fDeviceInit`（`:8762`）→ 读设备描述符参数 `device_params_init`（`:8771`）→ gear/power-mode 切换（`:8807-8821`）。
    - **gear 参数来源与当前行为**：link startup 后 UniPro 链路按 Linux 语义处于 PWM-G1（`drivers/ufs/core/ufshcd.c:5024-5025`）。本仓**从未发起 DME power-mode change（如 `PA_PWR_MODE` 切换 / `ufshcd_config_pwr_mode`）**，因此真机实际链路速率取决于 link startup 默认协商结果（通常 PWM-G1 或设备默认模式，真机未验证，**open-item**）；但 PHY 表固定写了 HS-G4 overlay。Linux 的 gear 来源链为：`ufs_qcom_set_host_params`（`drivers/ufs/host/ufs-qcom.c:907-916`）把 `hs_tx_gear = hs_rx_gear = ufs_qcom_get_hs_gear()`，而 `ufs_qcom_get_hs_gear`（`ufs-qcom.c:333-342`）在 `hw_ver.major >= 4` 时读 `REG_UFS_PARAM0`（`0xd0`，`drivers/ufs/host/ufs-qcom.h:34`）的最大支持 gear、否则回退 `UFS_HS_G3`；`ufs_qcom_set_phy_gear`（`ufs-qcom.c:865-905`）决定初始 `phy_gear`（`hw_ver.major < 4` 用 G2，`>=5` 按 `REG_UFS_DEBUG_SPARE_CFG` 中设备 major 可降到 G4），最终经 `ufshcd_negotiate_pwr_params`（`drivers/ufs/host/ufs-qcom.c:740` 调用；协商函数 `drivers/ufs/host/ufshcd-pltfrm.c:346` 起）和 `ufshcd_config_pwr_mode`（`drivers/ufs/core/ufshcd.c:8815`）切到双方最小公共 gear，并在切 HS 前 `ufs_qcom_dev_ref_clk_ctrl` 开设备 ref_clk（`drivers/ufs/host/ufs-qcom.c:765-768`）。

12. **块读写 `REQ` 提交、doorbell 轮询/中断模式与超时来源**：

    - **术语对应**：本仓不使用 Linux SCSI `REQ` 队列，单条 SCSI UTP 请求通过 **slot 0 的 UTRD 描述符 + UCD（Command/Response UPIU + PRDT）+ 写 `DOORBELL` 寄存器**提交（`DOORBELL` 偏移 `0x58`，`backend.h:87`）。
    - **Polled 还是 IRQ**：**纯寄存器 polled（无中断）**。依据：`IE` 在 `make_operational` 被写 0（`sm8150_ufs_backend.c:551`）；UTRD DW0 为 `(1u << 28) | (direction << 25)`（`:843-844` 读、`:935-936` 写），bit 31 `interrupt` 位为 0（位域布局 `include/ufs/ufshci.h:514-521`：LE 下 `interrupt:1` 是 DW0 最高位 bit 31，`data_direction:2` 在 bits 26:25，`command_type:4` 在 bits 31:28 — 注意 C 代码用 `(1u << 28)` 恰好将 `command_type=1` 写入 bits 31:28，`backend.h` 注释与 `ufshcd.c:2700-2781` 对应）；`sm8150_ufs_xnu_glue.c` 没有注册任何中断回调或 ISR。
    - **READ(10) 细节**（`sm8150_ufs_backend.c:1039-1085` → `ufs_read_chunk` `:793-891`）：
      - 前置校验：`initialized == 0 || dma_va == NULL` → `ERR_NOT_INITIALIZED`（`:1050-1052`，MMIO 前拦截）；`sector_count == 0` 或 `buffer == NULL` → `ERR_INVALID_ARGUMENT`；`lba > UINT32_MAX` 或 `sector_count - 1 > UINT32_MAX - lba`（32 位 LBA 溢出检查，`:1056-1059`）→ `ERR_OUT_OF_RANGE`；buffer 容量检查（`:1060-1063`）。
      - 分块：`chunk` 上限 `SM8150_UFS_READ_CHUNK_MAX_SECTORS` = `0x40000 / 4096 = 64` 扇区（`backend.h:204-205`），每扇区 4096 B，失败立即停止不重试（`:1065-1083`）。
      - `ufs_read_chunk` 填 UPIU：字节 0 `UPIU_TRANSACTION_COMMAND = 0x1`、字节 1 `UPIU_FLAGS_READ = 0x40`（`backend.h:123,125`；`include/ufs/ufs.h:82-100,102-114`）、`lun`/`task_tag` 均 0、`cmd_upiu[12..15]` BE32 期望数据长度（`:817-829`），SCSI CDB 从 `cmd_upiu + 16` 开始（对应 `include/uapi/scsi/scsi_bsg_ufs.h:148-153` `cdb` 位于 DW4）：opcode `0x28` READ(10)（`backend.h:131`；`include/scsi/scsi_proto.h:49`），CDB 字节 2–5 BE32 LBA、字节 7–8 BE16 transfer length（`sm8150_ufs_backend.c:831-840`；布局 `drivers/scsi/sd.c:1230-1243`）。
      - UTRD：`DW0 = 0x14000000`（`command_type=1`、`data_direction=DEVICE_TO_HOST=2`、`interrupt=0`；方向宏 `backend.h:128`；`include/ufs/ufshci.h:439-444`），`DW2` OCS 预置 `0xf`（`OCS_INVALID_COMMAND_STATUS`，`backend.h:121`），`DW4-5` 写 `ucd_pa` 64 位物理地址（`sm8150_ufs_backend.c:843-848`），`DW6` response length/offset 均为 `512/4 = 128` DWORDs、`DW7` PRDT 长度 1、偏移 `1024/4 = 256` DWORDs（`:849-854`），PRDT 单条写 `bounce_pa`（`dma_pa + 0x2000`）与 0-based 字节数 `bytes - 1`（`:856-859`）。UTRD/UCD 基址全部从 `dma_pa` 派生，写入前已经过 `CAP_64AS` 门控。
      - 门铃前 `dma_flush` UTRL/UCD 区（长度表达式为 `UTRL_OFFSET + UCD_OFFSET + 0x1000` = `0x2000` 字节，`:862-866`）与 bounce `bytes`（`:867-869`），失败返回 `ERR_DMA`。
      - 写 `DOORBELL = 1`（`:870`），然后 `ufs_wait_doorbell(state, 1)`（`:874` → `:768-791`）：循环最多 `SM8150_UFS_CMD_COMPLETE_POLL_COUNT` = `(1000*1000)/1000 = 1000` 次（`backend.h:162-163,175-177`），每次读 `DOORBELL` 检查 `(doorbell & 1) == 0`，否则 `delay_us(CMD_COMPLETE_POLL_INTERVAL_US = 1000)`（`backend.h:162`）；耗尽返回 `ERR_TIMEOUT`（`:790`）。超时来源：头部注释与 `backend.h` 引用 `drivers/ufs/core/ufshcd.c:3083-3116` —— 该处 `ufshcd_clear_cmd` 用 `utrl_clear` 后等门铃清 0，注释 “max. wait is 1 sec”、参数 `1000, 1000` µs（`:3111-3115`，经 `ufshcd_wait_for_register` `:741-760` 做 `val & mask` 比较）。Linux 正常命令完成则依赖 `UTP_TRANSFER_REQ_COMPL` 中断（`drivers/ufs/core/ufshcd.c:44-46`），本仓为纯门铃轮询。
      - **超时清理**：写 `UTRLCLR`（偏移 `0x5c`，`backend.h:88`）= `~clear_mask`（slot 0 即 `~1u = 0xFFFFFFFE`）并再调一次有界 `ufs_wait_doorbell`（`:876-880`）。极性核对：`ufshcd_utrl_clear`（`drivers/ufs/core/ufshcd.c:838-855`）无 `UFSHCI_QUIRK_BROKEN_REQ_LIST_CLR` 时最终也是写 `~mask`（`:855`），规范要求清除对应 slot 的 bit 写 **0**、不变 slot 写 **1**（`:843-853` 引述 UFSHCI 规范），且仅当 `UTRLRSR=1` 时有效（本仓已置 1）。本仓写 `~1u` **符合无 quirk 标准极性**，不是 bug。
      - 完成后 invalidate 描述符区和 bounce（`:882-889`）→ `ufs_finish_transfer`（`:728-766`）：读 `IS` 若非 0 则写回 W1C ack（`:736-745`）；检查 `UTRD OCS`（`utrd+8 & 0xf`）== `0`（`OCS_SUCCESS`）、响应 UPIU `rsp_upiu[0] == 0x21`（`UPIU_TRANSACTION_RESPONSE`，`backend.h:124`）、`rsp_upiu[6]`（`response` 字段）== 0、`rsp_upiu[7]`（`status` SCSI 状态）== 0（布局 `include/uapi/scsi/scsi_bsg_ufs.h:70-88`），否则 `ERR_TRANSPORT`（`sm8150_ufs_backend.c:747-755`）；再检查 `rsp_upiu[12..15]` BE32 残余长度（`residual_transfer_count`，Linux 对应 `drivers/ufs/core/ufshcd.c:5357`）为 0（`:756-764`）。
    - **XNU bdev 层到后端的路径**：`raphael_ufs_strategy`（`kernel/patches/xnu-11215.81.4/core/0003-bind-read-only-ufs-root-to-hfs-mount.patch:93-120`，`core/0005` 扩展写在 `kernel/patches/xnu-11215.81.4/core/0005-enable-read-write-hfs-root-with-flush-durability.patch:66-98`）把分区相对字节偏移交给 `raphael_ufs_kernel_read_bytes`/`write_bytes` → `sm8150_ufs_root_read_bytes`（`sm8150_ufs_root.c:231-274`）用 4096 B 扇区缓存换算绝对 LBA（`lba_start + sector`）→ `sm8150_ufs_read_root_sectors` → `sm8150_ufs_read_partition`（`sm8150_ufs.c:401-429`：检查 `ufs_state.initialized`、LBA 在 `root_lba_start..root_lba_end` 内、buffer 足够后调后端 `read_sectors`，非零统一映射 `SM8150_UFS_ERR_TRANSPORT` 不重试 `:424-427`）→ `root_read_sectors` → `sm8150_ufs_backend_read_sectors`。

### 1.4 写锁白名单与 `vfs_mountroot`（`core/0003`/`core/0005`）绑定条件

- **默认写锁双层关闭**：
  - Portable core：`ufs_state.write_unlocked` 初始为 `false`（`sm8150_ufs.c:23,90-93`），`SM8150_UFS_READ_ONLY` 常量宏值为 `1u`（`drivers/soc/sm8150/ufs/include/sm8150_ufs.h:34,94`）。`sm8150_ufs_write_partition` 在 `!ufs_state.initialized || !ufs_state.write_unlocked` 时先返回 `SM8150_UFS_ERR_WRITE_PROTECTED`（`sm8150_ufs.c:476-478`），随后 `validate_write_partition`（`:345-361`）要求 `id == ROOT`、`!read_only`、`addressable`、分区名等于 `SM8150_UFS_WRITE_WHITELIST_PARTITION` 且等于 `board_geometry.root_partition` 且 `root_fs == "hfsplus"`（否则 `ERR_WRITE_PROTECTED`），再经 `validate_write_descriptor` LBA/边界检查后才调 backend（`:479-497`）。
  - Backend：`state->writable` 初始为 0（`ufs_zero_bytes` 清零 `sm8150_ufs_backend.c:617`），`sm8150_ufs_backend_write_sectors` 与 `flush` 在 `writable == 0` 时返回 `SM8150_UFS_BACKEND_ERR_WRITE_PROTECTED`（`sm8150_ufs_backend.c:1117-1119,1160-1162`），unlock 需经 `sm8150_ufs_backend_set_writable` 且要求 `initialized != 0`（`:1093-1101`）。
  - 白名单来源：`boards/raphael/board.toml:75-82` `root_partition = "userdata"`、`root_fs = "hfsplus"`、`write_whitelist = ["userdata"]`。
- **`boot` 不可寻址**：`boot` 只有 `size_bytes`（`0x8000000`），`addressable = false`、`read_only = true`（`sm8150_ufs.c:240-249`），`validate_partition` 对 `!addressable` 返回 `SM8150_UFS_ERR_NOT_SUPPORTED`（`sm8150_ufs.c:289-291`）。根分区 LBA 范围为 `507904..123365370`、扇区 `4096`（`boards/raphael/board.toml:77-80`，`sm8150_ufs.c:31-34`）。
- **`vfs_mountroot()` 绑定条件**：
  - `core/0003` 在 `raphael_xnu_mount_hfs_root`（`kernel/patches/xnu-11215.81.4/core/0003-bind-read-only-ufs-root-to-hfs-mount.patch:240-275`）中要求 `sector_size == RAPHAEL_UFS_DEVICE_SECTOR_SIZE (4096)`、`lba_end >= lba_start`（`:246-253`），通过 `bdevsw_add` 注册 `raphael_ufs_bdevsw`（`:254-258`）后设置全局 `rootdev = makedev(raphael_bmajor, 0)`、`rootdevice` 名称、`mountroot = NULL`，最后调用 `vfs_mountroot()`（`:263-267`）。HFS+ 文件系统类型由 `core/0002` 在 `bsd_init` 挂载前注册（`kernel/patches/xnu-11215.81.4/core/0002-add-built-in-apple-oss-hfs-filesystem.patch:106-107` 调 `raphael_hfs_register`，定义于同文件 `:175` 起），XNU 的 `vfs_mountroot` 按 root 设备与文件系统类型匹配挂载。
  - `core/0003` 原始限制 `read_only == 0` 返回 `EINVAL`（`0003` patch `:246-248`）；`core/0005` 放宽为 `read_only` 必须属于 `{0,1}`（`kernel/patches/xnu-11215.81.4/core/0005-enable-read-write-hfs-root-with-flush-durability.patch:158-163`），并在 `vfs_mountroot()` 期间置 `raphael_root_mounting_rw = (read_only == 0)`（`0005` patch `:168-171`），由 `vfs_rootmountalloc_internal` 钩子在该标志为真时清除 `mp->mnt_flag` 中的 `MNT_RDONLY`（`0005` patch `:245-265`；`MNT_RDONLY | MNT_ROOTFS` 初始赋值见 `0005` patch `:255` 上下文行）。
  - `core/0005` 同时把 `DKIOCISWRITABLE` 改为 `raphael_root_writable ? 1 : 0`（`0005` patch `:106-109`）、`DKIOCSYNCHRONIZE` 转发 `raphael_ufs_kernel_flush()`（失败返回 `EIO`，只读返回 `EROFS`，`0005` patch `:146-152`），保持 `DKIOCUNMAP` 为 `EROFS`（`0005` patch `:151-152`）。
  - 失败语义：`bsd_init` 包装代码对 `raphael_kernel_mount_root()` 非零返回直接 `panic`（`core/0005` patch `:211-218`），无回退 root 循环；成功后因 `raphael_root_unsealed = 1` 跳过 `IOSecureBSDRoot(rootdevice)`（`0005` patch `:220-225`），并将 `FSIOC_KERNEL_ROOTAUTH` 失败降级为打印警告继续（`kernel/patches/xnu-11215.81.4/core/0003-bind-read-only-ufs-root-to-hfs-mount.patch:333-347`）。

### 1.5 `kernel/subsystems/storage/manifest.toml` 的 `limits` / `next_action` 原文与代码核对

`kernel/subsystems/storage/manifest.toml:17-24` 原文如下（未修改该文件）：

- **`next_action`（`:17`）原文**：
  > T-M2-05: host tests and kernel CI cover whitelisted UFS write/flush/durability and XNU HFS+ read-write root binding; T-M2-14: root read-write mount feeds the host-tested launchd/firstboot/health-marker path; T-M2-16: collect real-device read/write/flush/root mount evidence
- **`limits`（`:19-23`）原文要点**：
  1. `:19` `"Default write lock remains closed (READ_ONLY=1): writes require the explicit root unlock, only the userdata root partition matching board.toml [storage].write_whitelist is writable, and boot/unknown/non-whitelisted partitions are rejected before any backend call; WRITE(10) and SYNCHRONIZE CACHE(10) errors propagate without retry; no trim/UNMAP, journal creation/replay, filesystem repair, recovery journal or external GPT partition write is implemented"`
  2. `:20` `"Root filesystem is reused from XNU's existing HFS+ implementation via the built-in RAPHAEL_HFS binding (Apple OSS hfs-677.81.4 staged by kernel/setup from pins/xnu.toml [hfs], never copied into this repository); no custom filesystem parser is added; T-M2-05 mounts the single userdata root read-write via the minimal root-flag hook and serves bdevsw B_WRITE/DKIOCSYNCHRONIZE/DKIOCISWRITABLE, while T-M1-25 read-only portable API/behavior remains intact"`
  3. `:21` `"T-M1-25/T-M2-05 kernel glue implements the sourced UFSHCI/QMP UFS PHY/reset/clock/DMA read+write backend and XNU HFS+ VFS mount binding; regulator/PHY GDSC/AUX/CLKREF exact rates/SMMU/ICE/interrupts and full device enumeration/gear negotiation remain pending T-M2-16 evidence (injected/deliberately omitted, never invented)"`
  4. `:22` `"Only the userdata root LBA range from board.toml is addressable; boot has only a size constraint (no LBA range in board.toml), is never readable/writable, and no other partitions are touched; byte I/O is 512-byte aligned (XNU DEV_BSIZE) with 4096-byte sector RMW"`
  5. `:23` `"Unsealed research root skips IOSecureBSDRoot and treats FSIOC_KERNEL_ROOTAUTH failure as a warning (no sealing/AMFI added); no rootfs image build (T-M2-04/T-M2-18) and no real-device write/flush/root mount evidence until T-M2-16"`

**逐条与代码核对结论（供主控后续刷新 manifest 参考，本卡不改）**：

| 条目 | 核对结论 | 依据与需修正/补充的精确措辞 |
| --- | --- | --- |
| `limits[0]` 默认写锁 | **核心机制准确，但 `READ_ONLY=1` 表述易误导，且需区分 portable 默认值与 XNU 入口** | `SM8150_UFS_READ_ONLY = 1u` 只是常量宏（`drivers/soc/sm8150/ufs/include/sm8150_ufs.h:94`），真正执行写门控的是运行时布尔 `ufs_state.write_unlocked=false`（`sm8150_ufs.c:93,476-478`）和 backend `writable=0`（`sm8150_ufs_backend.c:1117`）。白名单与 boot/unknown 拒绝在 backend 调用前完成（`sm8150_ufs.c:345-361,476-492`）；WRITE(10)/SYNC CACHE 错误不重试（`sm8150_ufs.c:494-498,521-524`）；无 UNMAP/trim/journal（`sm8150_ufs_backend.c` 无 UNMAP opcode）。**注意**：XNU 当前默认入口 `raphael_kernel_mount_root` 在 `sm8150_ufs_xnu_glue.c:251` 调 RW mount 并立即走 `unlock_root_writes` 解锁 userdata，因此“Default write lock remains closed”只对未解锁前的 portable 初始态成立，不是 `bsd_init` 最终挂载态 |
| `limits[1]` HFS+ 复用与 RW 绑定 | **准确** | `core/0002` 内置 `RAPHAEL_HFS`、不自带文件系统解析器；`core/0005` 挂载 RW 并提供 `B_WRITE`/`DKIOCSYNCHRONIZE`/`DKIOCISWRITABLE`（`0005` patch `:106-109,146-150`）；RO portable API `sm8150_ufs_mount_root_read_only` 与 `sm8150_ufs_root_mount` 仍存在（`sm8150_ufs.c:527`、`sm8150_ufs_root.c:221`） |
| `limits[2]` GDSC/AUX/CLKREF 等缺口 “injected/deliberately omitted” | **“未实现/未验证”准确，但 “injected（已注入）” 对真实根路径不成立** | `hw.power_on` 确实是 `struct sm8150_ufs_backend_hw` 的注入回调（`drivers/soc/sm8150/ufs/include/sm8150_ufs_backend.h:291`），但根编排层硬编码 `power_on = NULL`（`sm8150_ufs_root.c:181`）且 `sm8150_ufs_root_ops` 无此字段（`sm8150_ufs_root.h:28-47`），因此真实路径**没有注入任何 regulator/GDSC 上电实现**；AUX/CLKREF 连 `clock-rpmh` 的 `enum sm8150_clock_id` 都不在（见 §2.4），也不存在对应 vote 注入点；PHY GDSC/AUX/CLKREF 既无注入也无显式投票，只有 controller `clock_vote` 是真实执行的。另：`ice_core_clk` 分支本身已被 `prepare_clocks` 使能（`sm8150_ufs.c:62`），但 ICE 引擎/加密（`REG_UFS_ICE` 窗口 `0x1d90000`）未使用未映射（`sm8150_ufs_root.c:163-166` 只映射 std/PHY/GCC）。建议主控把 `(injected/deliberately omitted, never invented)` 改为 `(hooks not wired on root path / deliberately omitted / pending hardware readback, never invented)` |
| `limits[3]` LBA 范围与 512 字节对齐 | **“仅 userdata 可寻址、boot 不可读写”准确；“byte I/O is 512-byte aligned”只对写路径成立** | `sm8150_ufs_root_write_bytes` 强制 `byte_offset % 512 == 0` 且 `byte_count % 512 == 0`，否则 `SM8150_UFS_ERR_UNALIGNED`（`sm8150_ufs_root.c:294-297`，`SM8150_UFS_LOGICAL_BLOCK_SIZE = 512` 在 `sm8150_ufs.h:89`），非整 4096 B 走 4096 B 缓存 RMW（`:310-322`）；但 `sm8150_ufs_root_read_bytes`（`sm8150_ufs_root.c:241-272`）只查非 0/非 NULL/范围不越界，**允许任意字节偏移和长度**并通过 4096 B 扇区缓存切片返回（测试也显式验证非对齐读，如 `drivers/soc/sm8150/ufs/tests/test_ufs_xnu_glue.c:584-588`）。另外 `core/0005` 把 `DKIOCGETMINSEGMENTALIGNMENTBYTECOUNT` 设为 `RAPHAEL_UFS_DEVICE_SECTOR_SIZE`（4096，`core/0003` patch `:141-142`），bdev 层向 HFS+ 报告的物理最小对齐是 4096 |
| `limits[4]` unsealed root / 无 rootfs 构建 / 无真机证据 | **准确** | `core/0003` 跳过 `IOSecureBSDRoot`、rootauth 失败仅警告；`device_smoke = []`、`evidence = []`（`manifest.toml:14,16`）与未做真机 UFS 验证一致 |
| `next_action` | **指向清晰但任务编号状态需主控核对** | 仍写 “T-M2-16: collect real-device ... evidence”；而 M1 近期 Gate 依赖是 `T-M1-16` / `PRE-MORTEM.md` D1（`docs/PRE-MORTEM.md:74`）的只读 UFS+HFS+ 根挂载，建议主控补充指向本报告及 `T-M1-16` retry-10 只读根挂载取证顺序。另：`docs/PRE-MORTEM.md:75` 的 D2 行仍写旧结论“`CAP_64AS` 未检查 / `IOMallocContiguous` 未限 `<4G`”，已被本分支 `T-M2-20` 修复（`sm8150_ufs_backend.c:678-683` 与 `sm8150_ufs_xnu_glue.c:133-137`），属另一处过期文档记录（本卡不改） |

---

## 2. clock / GDSC / 复位 / PHY 电源依赖（DTS + Linux 参照）

### 2.1 pinned `sm8150.dtsi` 控制器节点与 PHY 节点全量解析

#### (a) UFS 控制器节点 `ufs_mem_hc: ufshc@1d84000`（`arch/arm64/boot/dts/qcom/sm8150.dtsi:2066-2114`）

| 属性 | 值 | 行号 |
| --- | --- | --- |
| label / 节点名 | `ufs_mem_hc` / `ufshc@1d84000` | `:2066` |
| `compatible` | `"qcom,sm8150-ufshc"`, `"qcom,ufshc"`, `"jedec,ufs-2.0"` | `:2067-2068` |
| `reg` / `reg-names` | `0x01d84000` 大小 `0x2500`（`"std"`）；`0x01d90000` 大小 `0x8000`（`"ice"`） | `:2069-2071` |
| `interrupts` | `GIC_SPI 265 IRQ_TYPE_LEVEL_HIGH`（本仓未使用中断） | `:2072` |
| `phys` / `phy-names` | `<&ufs_mem_phy>` / `"ufsphy"` | `:2073-2074` |
| `lanes-per-direction` | `<2>`（2 lane） | `:2075` |
| `#reset-cells` | `<1>`（因为控制器同时是 PHY 复位的 provider，见 PHY `resets`） | `:2076` |
| `resets` / `reset-names` | `<&gcc GCC_UFS_PHY_BCR>` / `"rst"`（`GCC_UFS_PHY_BCR` 宏值 = **25**，`include/dt-bindings/clock/qcom,gcc-sm8150.h:238`；对应 GCC 寄存器偏移 `0x77000`，`drivers/clk/qcom/gcc-sm8150.c:3716`） | `:2077-2078` |
| `iommus` | `<&apps_smmu 0x300 0>`（SM8150 `apps_smmu` SID `0x300`；本仓 SMMU 映射未做，属 open-item/缺口） | `:2080` |
| `clocks` / `clock-names` | 9 组 phandle+id / 名称，见下表 | `:2082-2101` |
| `freq-table-hz` | 见下表（`core_clk`/`core_clk_unipro` 为 `37500000..300000000`，`ice_core_clk` 为 `0..300000000`，其余 `<0 0>`） | `:2102-2111` |
| `assigned-clocks` / `assigned-clock-rates` | **无**（相邻 PCIe 节点 `:2060-2061` 有，UFS 节点 `:2066-2114` 内无） | — |
| `power-domains` | **控制器节点无 `power-domains` 属性**（不要误把 PHY 节点的 GDSC 当控制器属性） | — |
| `*-supply` | **mainline 节点无任何 `*-supply` 属性**（供电在板级 dtsi 添加，见 §2.3） | — |
| `status` | `"disabled"`（由板级 overlay 打开） | `:2113` |

**控制器 9 个时钟 phandle / clock-id / 宏名对照表**（phandle 标签 `&gcc` 对应 `gcc: clock-controller@100000`，基址 `0x00100000` 大小 `0x1f0000`，`arch/arm64/boot/dts/qcom/sm8150.dtsi:905-907`，GCC `#power-domain-cells = <1>`、时钟单元 `#clock-cells = <1>` 在 `:908-910`；`&rpmhcc` 对应 `rpmhcc: clock-controller` 于 `apps_rsc` 内，`arch/arm64/boot/dts/qcom/sm8150.dtsi:4462-4467`）：

| 顺序 | `clock-names` | DT 行号 | phandle + 宏名 | 宏编号与宏定义行号 | GCC CBCR 分支偏移（若适用） | `freq-table-hz` min..max |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | `core_clk` | `:2083,2093` | `&gcc GCC_UFS_PHY_AXI_CLK` | **157**（`include/dt-bindings/clock/qcom,gcc-sm8150.h:167`） | `0x77010`（`drivers/clk/qcom/gcc-sm8150.c:2938-2955`） | `37500000..300000000`（`:2103`） |
| 2 | `bus_aggr_clk` | `:2084,2094` | `&gcc GCC_AGGRE_UFS_PHY_AXI_CLK` | **3**（`qcom,gcc-sm8150.h:13`） | `0x770c0`（`gcc-sm8150.c:1160-1177`） | `0..0`（`:2104`） |
| 3 | `iface_clk` | `:2085,2095` | `&gcc GCC_UFS_PHY_AHB_CLK` | **156**（`qcom,gcc-sm8150.h:166`） | `0x77014`（`gcc-sm8150.c:2923-2936`） | `0..0`（`:2105`） |
| 4 | `core_clk_unipro` | `:2086,2096` | `&gcc GCC_UFS_PHY_UNIPRO_CORE_CLK` | **169**（`qcom,gcc-sm8150.h:179`） | `0x77058`（`gcc-sm8150.c:3091-3108`） | `37500000..300000000`（`:2106`） |
| 5 | `ref_clk` | `:2087,2097` | `&rpmhcc RPMH_CXO_CLK` | **0**（`include/dt-bindings/clock/qcom,rpmh.h:9` `RPMH_CXO_CLK`；RPMh `clock-names = "xo"` `clocks = <&xo_board>` `sm8150.dtsi:4465-4466`，`xo_board` 为 `38400000` Hz 固定时钟 `sm8150.dtsi:32-36`） | RPMh `xo.lvl` 资源 vote（非 GCC CBCR） | `0..0`（`:2107`） |
| 6 | `tx_lane0_sync_clk` | `:2088,2098` | `&gcc GCC_UFS_PHY_TX_SYMBOL_0_CLK` | **168**（`qcom,gcc-sm8150.h:178`） | `0x77018`（`gcc-sm8150.c:3079-3089`） | `0..0`（`:2108`） |
| 7 | `rx_lane0_sync_clk` | `:2089,2099` | `&gcc GCC_UFS_PHY_RX_SYMBOL_0_CLK` | **166**（`qcom,gcc-sm8150.h:176`） | `0x7701c`（`gcc-sm8150.c:3053-3063`） | `0..0`（`:2109`） |
| 8 | `rx_lane1_sync_clk` | `:2090,2100` | `&gcc GCC_UFS_PHY_RX_SYMBOL_1_CLK` | **167**（`qcom,gcc-sm8150.h:177`） | `0x770ac`（`gcc-sm8150.c:3066-3076`） | `0..0`（`:2110`） |
| 9 | `ice_core_clk` | `:2091,2101` | `&gcc GCC_UFS_PHY_ICE_CORE_CLK` | **160**（`qcom,gcc-sm8150.h:170`） | `0x7705c`（`gcc-sm8150.c:2976-2993`） | `0..300000000`（`:2111`） |

#### (b) UFS PHY 节点 `ufs_mem_phy: phy@1d87000`（`arch/arm64/boot/dts/qcom/sm8150.dtsi:2116-2135`）

| 属性 | 值 | 行号 / 宏来源 |
| --- | --- | --- |
| label / 节点名 / compatible | `ufs_mem_phy` / `phy@1d87000` / `"qcom,sm8150-qmp-ufs-phy"` | `:2116-2117` |
| `reg` | `0x01d87000` 大小 `0x1000` | `:2118` |
| `clock-names` / `clocks` | 3 个：`"ref"` = `<&rpmhcc RPMH_CXO_CLK>`（宏编号 **0**，`include/dt-bindings/clock/qcom,rpmh.h:9`）；`"ref_aux"` = `<&gcc GCC_UFS_PHY_PHY_AUX_CLK>`（宏编号 **163**，`include/dt-bindings/clock/qcom,gcc-sm8150.h:173`）；`"qref"` = `<&gcc GCC_UFS_MEM_CLKREF_CLK>`（宏编号 **155**，`qcom,gcc-sm8150.h:165`） | `:2120-2125` |
| `power-domains` | `<&gcc UFS_PHY_GDSC>`：phandle 指向 **`gcc`** 节点（`sm8150.dtsi:905`），单元值宏 `UFS_PHY_GDSC` = **3**（`include/dt-bindings/clock/qcom,gcc-sm8150.h:250`） | `:2127` |
| `resets` / `reset-names` | `<&ufs_mem_hc 0>` / `"ufsphy"` —— 指向 **UFS 控制器节点自身的 reset controller**（id 0），不是 GCC BCR！Linux 由 `ufs_qcom` 注册 1 个 reset provider（`drivers/ufs/host/ufs-qcom.c:1067-1074` `nr_resets = 1`），其 assert/deassert 实现为 `ufs_qcom_reset_assert`/`deassert`（`drivers/ufs/host/ufs-qcom.c:976-999`），内部翻转 `REG_UFS_CFG1` 的 `UFS_PHY_SOFT_RESET` bit 1（`drivers/ufs/host/ufs-qcom.h:149-169`）并各延时 1 ms（`1000..1100` µs） | `:2129-2130` |
| `#phy-cells` / `status` | `<0>` / `"disabled"` | `:2132,2134` |
| `assigned-clocks` / `assigned-clock-rates` / `*-supply` | mainline PHY 节点均 **无** 这些属性 | — |

PHY 3 个时钟对应 GCC 硬件参数（来源 `drivers/clk/qcom/gcc-sm8150.c`）：

- `ref_aux`（`GCC_UFS_PHY_PHY_AUX_CLK` = 163）：分支结构体 `gcc_ufs_phy_phy_aux_clk`（`drivers/clk/qcom/gcc-sm8150.c:3014-3031`）：`enable_reg = 0x77090`、`enable_mask = BIT(0)`、`halt_reg = 0x77090`、`halt_check = BRANCH_HALT`、`hwcg_reg = 0x77090`、`hwcg_bit = 1`；父 RCG 为 `gcc_ufs_phy_phy_aux_clk_src`（`:973-986`），`cmd_rcgr = 0x77094`、`hid_width = 5`、`freq_tbl = ftbl_gcc_pcie_0_aux_clk_src`（`:978`）。该频率表内容在 `drivers/clk/qcom/gcc-sm8150.c:313-316`：`F(9600000, P_BI_TCXO, 2, ...)` 与 `F(19200000, P_BI_TCXO, 1, ...)`，即最高 **19.2 MHz**（`P_BI_TCXO` 源，来自 CXO/TCXO 19.2 MHz）。
- `qref`（`GCC_UFS_MEM_CLKREF_CLK` = 155，即 **CLKREF**）：分支结构体 `gcc_ufs_mem_clkref_clk`（`drivers/clk/qcom/gcc-sm8150.c:2910-2921`）：`enable_reg = 0x8c000`、`enable_mask = BIT(0)`、`halt_reg = 0x8c000`、`halt_check = BRANCH_HALT`、**无独立 RCG**（`.hw.init` 无 `.parent_hws`，属于固定门控分支）。注意 USB 也有一个名字相近但完全不同的时钟 `GCC_USB3_SEC_CLKREF`（本仓已支持 USB 用的那个，`boards/raphael/board.toml:1132-1142` 偏移 `0x8c028`），**不能与 UFS 的 `0x8c000` 混淆**。

### 2.2 GDSC 归属与证据（不猜地址，全部给 pinned 出处）

- **控制器 `ufs_mem_hc` 没有 `power-domains`**（`arch/arm64/boot/dts/qcom/sm8150.dtsi:2066-2114` 全段无此属性），因此主线上 UFS 控制器不是单独 genpd `power-domains` 消费者；它的 HBA 电源由 Linux `ufshcd` 的 `vdd-hba` vreg 管理（`ufshcd_init_hba_vreg`/`ufshcd_setup_hba_vreg`，调用点 `drivers/ufs/core/ufshcd.c:9328,9332`）。
- **PHY `ufs_mem_phy` 有 `power-domains = <&gcc UFS_PHY_GDSC>`**（`arch/arm64/boot/dts/qcom/sm8150.dtsi:2127`）。phandle `&gcc` 是 GCC 时钟控制器节点（`arch/arm64/boot/dts/qcom/sm8150.dtsi:905`，含 `#power-domain-cells = <1>` `:910`），`UFS_PHY_GDSC` 宏编号为 **3**（`include/dt-bindings/clock/qcom,gcc-sm8150.h:250`）。
- Linux GCC 驱动中该 GDSC 的硬件对象是 `ufs_phy_gdsc`（`drivers/clk/qcom/gcc-sm8150.c:3442-3449`，注册在 GCC gdsc 表 `[UFS_PHY_GDSC]` `drivers/clk/qcom/gcc-sm8150.c:3730`）：
  - `.gdscr = 0x77004`（相对 GCC 基址 `0x100000` 的偏移，物理地址 `0x100000 + 0x77004 = 0x107704`）；
  - `.pd.name = "ufs_phy_gdsc"`，`.pwrsts = PWRSTS_OFF_ON`，`.flags = POLL_CFG_GDSCR`。
  - GDSC 电源开启/状态位宏 `PWR_ON_MASK = BIT(31)`（`0x80000000`）见 `drivers/clk/qcom/gdsc.c:20`（读状态判断在 `gdsc.c:88` `val & PWR_ON_MASK`），`gdsc_enable` 电源域回调入口在 `drivers/clk/qcom/gdsc.c:259`。在 Linux 中 genpd 框架在 PHY 设备 probe/attach 时自动上电该 GDSC；本仓**没有 GDSC genpd/电源域框架**，既没有打开 `0x77004` 的逻辑，也没有只读检查它的逻辑。
- 另外 PHY 供电属性 `power-domains` 与 vendor DT 的 `vdd-hba-supply = <&ufs_phy_gdsc>`（见下节）标签同名但层次不同：vendor 固定 regulator 标签 `ufs_phy_gdsc` 是板级供电轨引用；mainline `<&gcc UFS_PHY_GDSC>` 是 GCC 内部 GDSC 电源域。两者都指向“UFS PHY 电源开关必须先打开”这一事实，但在本仓代码里**均未实现、未检查**。
- **真机当前状态**：UFS PHY GDSC（`0x77004` bit 31）在 M1 UFS init 前究竟是 ON 还是 OFF —— **open-item**（ABL 曾引导 Android 可能遗留 GDSC 开启，但本仓无真机读回证据，不能假设）。

### 2.3 供电 `*-supply`：mainline 与 raphael 厂商 DTS 对照

- **mainline pinned `sm8150.dtsi`**：控制器 `ufs_mem_hc`（`:2066-2114`）和 PHY `ufs_mem_phy`（`:2116-2135`）**都没有** `vdd-hba-supply`、`vcc-supply`、`vccq2-supply`、`vdda-phy-supply` 或 `vdda-pll-supply`。Linux 对这些 vreg 的获取都是 optional/failable-optional 处理（`ufshcd_hba_init` 在 `drivers/ufs/core/ufshcd.c:9328,9332,9347,9351` 调 `init/setup_vreg`），PHY 侧 `qmp_phy_vreg_l` 名字为 `"vdda-phy"`, `"vdda-pll"`（`drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1049-1050`）。
- **pinned raphael 厂商 DTS（`[raphael-dts]`，LineageOS commit `59220a04...`）**（厂商 label 为 `ufshc_mem`/`ufsphy_mem`，与 mainline label `ufs_mem_hc`/`ufs_mem_phy` 命名不同）：
  - PHY `&ufsphy_mem`（`arch/arm64/boot/dts/qcom/xiaomi/overlay/common/xiaomi-sm8150-common.dtsi:428-438`）：
    - `vdda-phy-supply = <&pm8150_l5>`，并带 `vdda-phy-always-on`（`:431-432`）
    - `vdda-pll-supply = <&pm8150l_l3>`（`:433`）
    - 电流上限 `vdda-phy-max-microamp = <90200>`、`vdda-pll-max-microamp = <19000>`（`:434-435`）
    - `compatible = "qcom,ufs-phy-qmp-v4"`（`:429`），`status = "ok"`（`:437`）
  - 控制器 `&ufshc_mem`（`arch/arm64/boot/dts/qcom/xiaomi/overlay/common/xiaomi-sm8150-common.dtsi:440-453`）：
    - `vdd-hba-supply = <&ufs_phy_gdsc>` 与 `vdd-hba-fixed-regulator`（`:441-442`）——厂商 DTS 把 PHY GDSC 当作 HBA 的固定供电轨
    - `vcc-supply = <&pm8150_l10>`（`:443`），`vcc-voltage-level = <2950000 2960000>`（`:444`，即 2.95–2.96 V）
    - `vccq2-supply = <&pm8150_s4>`（`:445`）
    - `vcc-max-microamp`/`vccq2-max-microamp` 均为 `<750000>`（`:446-447`）
    - `qcom,vddp-ref-clk-supply = <&pm8150_l9>`，`qcom,vddp-ref-clk-max-microamp = <100>`（`:449-450`）——这是 **UFS 设备的 ref_clk 供电轨 `vddp-ref-clk`**，与控制器/PHY 内部参考时钟是不同概念
    - `status = "ok"`（`:452`）
  - 在 `arch/arm64/boot/dts/qcom/xiaomi/overlay/raphael/raphael-sm8150.dtsi`（同 pinned commit）中**未发现**对 UFS 节点或上述供电的补充覆盖。
  - **本仓现状**：`boards/raphael/board.toml [storage]`（`:61-101`）没有记录任何 PMIC regulator phandle/电压参数，本仓 UFS/SPMI 驱动也没有在 UFS init 前配置 `pm8150_l5`/`pm8150l_l3`/`pm8150_l10`/`pm8150_s4`/`pm8150_l9` 的逻辑。**这些 LDO/降压轨与 UFS 设备本体 `vcc` 上电状态在 UFS init 前是否已由 ABL 保持，均为 open-item**（不臆造已上电）。

### 2.4 `board.toml` + `clock-rpmh` 已实现/已调用 vote 对照（含 CLKREF 核心结论）

本仓 UFS 真实路径只调用 `sm8150_ufs_prepare_clocks()`（`drivers/soc/sm8150/ufs/src/sm8150_ufs.c:211-224`），它只对固定 9 元素数组 `ufs_clock_sequence`（`sm8150_ufs.c:53-63`）逐个调 `sm8150_clock_enable()`（`drivers/soc/sm8150/clock-rpmh/src/sm8150_clock_rpmh.c:832-858`）。

`sm8150_clock_enable` 的实际语义（核对源码，非臆测）：
- 前置条件 `clock_state.initialized`（`:837-839`，由早期 `raphael_bringup_init` 的 `sm8150_clock_rpmh_init` 满足，`drivers/board/raphael/bringup/src/raphael_bringup.c:260`）。
- GCC 分支（`enum sm8150_clock_id` 见 `drivers/soc/sm8150/clock-rpmh/include/sm8150_clock_rpmh.h:126-147`）：`mmio_update_bits(enable_reg, mask, mask)`（`sm8150_clock_rpmh.c:852-856`；`mmio_*` 自动加 `SM8150_CLOCK_GCC_BASE = 0x100000` 基址，`:566-606`），然后 `branch_wait`（`:857` → `:644-687`）：
  - `halt_check == skip`（3）：直接返回 OK（`:649-651`）；
  - 若 `hwcg_reg != 0` 且 CBCR `hwcg_bit`（bit 1）已置 1，直接返回 OK 不查 halt（`:652-664`）；
  - 否则轮询最多 `200` 次（`SM8150_CLOCK_BRANCH_HALT_COUNT`）× `1` µs 延时检查 `CBCR_CLK_OFF`（`0x80000000`）/`NOC_FSM_STATUS`（`0x70000000`）（`:666-684`，超时 `ERR_TIMEOUT`）。
- RPMh `CXO`/`CXO_A`：`rpmh_clock_apply`（`:843-847` → `:735-755`）聚合 sleep/wake/active 状态掩码，向 RPMh RSC TCS 发 `"xo.lvl"` 地址命令，数据为 `SM8150_RPMH_CXO_ON_VALUE = 0x3`（`drivers/soc/sm8150/clock-rpmh/include/sm8150_clock_rpmh.h:55-59`），ACTIVE 状态用 `wait_for_completion = true` 同步等待（`:703` 附近），发送失败恢复本地状态并返回 `ERR_TRANSPORT`。

逐项对照表：

| 时钟 | DTS 归属 / 宏（编号） | `board.toml` / `clock-rpmh` 是否建模 | `prepare_clocks` 是否 vote | 缺口与风险（附行号） |
| --- | --- | --- | --- | --- |
| `core_clk` | 控制器 #1 `GCC_UFS_PHY_AXI_CLK`（157） | 已建模：`[[clock.gcc_branch]]` `gcc_ufs_phy_axi_clk` `boards/raphael/board.toml:977-986`（CBCR `0x77010`），enum `SM8150_CLOCK_GCC_UFS_PHY_AXI`（`sm8150_clock_rpmh.h:127`），RCG `cmd_rcgr = 0x77020`（`board.toml:1181-1184`、`drivers/soc/sm8150/clock-rpmh/include/sm8150_clock_rpmh_facts.h:159`） | **是**（第 1 个，`sm8150_ufs.c:54`） | **未调 `set_rate`**：只置 CBCR enable 位，RCG `0x77020` 的源/分频保持 bootloader 遗留值；DTS 要求 `37500000..300000000`（`sm8150.dtsi:2103`），若遗留为 19.2 MHz CXO 默认则低于 37.5 MHz 下限（**open-item**，需真机读 `CFG_RCGR` `0x77024`）。`core_clk` 最低频率与 `SYS1CLK_1US`/`PA_VS_CORE_CLK_40NS_CYCLES` 计算直接相关 |
| `bus_aggr_clk` | 控制器 #2 `GCC_AGGRE_UFS_PHY_AXI_CLK`（3） | 已建模：`board.toml:989-998` CBCR `0x770c0`（共享 RCG `0x77020`） | **是**（第 2 个，`sm8150_ufs.c:55`） | 同共享 RCG 频率未显式设定 |
| `iface_clk` | 控制器 #3 `GCC_UFS_PHY_AHB_CLK`（156） | 已建模：`board.toml:1001-1010` CBCR `0x77014`（无 RCG） | **是**（第 3 个，`sm8150_ufs.c:56`） | AHB 总线接口时钟，Linux `setup_clocks` 必开项之一 |
| `core_clk_unipro` | 控制器 #4 `GCC_UFS_PHY_UNIPRO_CORE_CLK`（169） | 已建模：`board.toml:1013-1022` CBCR `0x77058`，RCG `0x77078`（`board.toml:1196`、`sm8150_clock_rpmh_facts.h:167`） | **是**（第 4 个，`sm8150_ufs.c:57`） | **未调 `set_rate`**，DTS 要求 `37500000..300000000`（`sm8150.dtsi:2106`）；Linux 标记 `keep_link_active = true`（`drivers/ufs/host/ufs-qcom.c:1102-1104`）。实际频率 **open-item** |
| `ref_clk`（控制器参考时钟 / XO） | 控制器 #5 `RPMH_CXO_CLK`（0） | 已建模：`SM8150_CLOCK_RPMH_CXO`（`sm8150_clock_rpmh.h:144`），RPMh `"xo.lvl"` 参数在 `board.toml:948-953`（on value `0x3`） | **是**（第 **5** 个，`sm8150_ufs.c:58`） | **vote 已做但顺序偏后**：排在 4 个 GCC UFS 分支之后（`sm8150_ufs.c:54-58`），Linux 是先 `set_rate` 再统一 `clk_prepare_enable` 且把 `ref_clk` 标为 `keep_link_active`（`drivers/ufs/host/ufshcd-pltfrm.c:99-100`）。另注意 XNU `clock-rpmh` 的 CXO 输出频率计算为 `38400000 / 2 = 19200000` Hz（`drivers/soc/sm8150/clock-rpmh/src/sm8150_clock_rpmh.c:947`，分频宏 `sm8150_clock_rpmh.h:57`），对应 **19.2 MHz** 参考时钟（另需核对设备 `bRefClkFreq` 属性与实际 19.2/38.4 MHz 匹配——见下方 CLKREF 专条） |
| `tx_lane0_sync_clk` | 控制器 #6 `GCC_UFS_PHY_TX_SYMBOL_0_CLK`（168） | 已建模：`board.toml:1025-1034` CBCR `0x77018`，`halt_check = "skip"` | **是**（第 6 个，`sm8150_ufs.c:59`） | `halt_check = skip` 使能后不等 halt；lane symbol clock 源是 PHY PLL 输出（Linux 在 PHY power-on 后再调 `enable_lane_clks`，`drivers/ufs/host/ufs-qcom.c:430-435`）。Linux 早期 `setup_clocks` 列表循环也会使能它们（`drivers/ufs/core/ufshcd.c:9168-9193`），所以顺序差异本身非定论，但真机 CBCR/PLL 状态 **open-item** |
| `rx_lane0_sync_clk` | 控制器 #7 `GCC_UFS_PHY_RX_SYMBOL_0_CLK`（166） | 已建模：`board.toml:1037-1046` CBCR `0x7701c`，`skip` | **是**（第 7 个，`sm8150_ufs.c:60`） | 同上 |
| `rx_lane1_sync_clk` | 控制器 #8 `GCC_UFS_PHY_RX_SYMBOL_1_CLK`（167） | 已建模：`board.toml:1049-1058` CBCR `0x770ac`，`skip` | **是**（第 8 个，`sm8150_ufs.c:61`） | 同上 |
| `ice_core_clk` | 控制器 #9 `GCC_UFS_PHY_ICE_CORE_CLK`（160） | 已建模：`board.toml:1061-1070` CBCR `0x7705c`，RCG `0x77060` | **是**（第 9 个，`sm8150_ufs.c:62`） | ICE 引擎本路径根本不用（`ice` MMIO 未映射），但被提前 vote；未设 RCG `0x77060` 频率（DTS `0..300000000` `sm8150.dtsi:2111`） |
| **`ref_aux`（PHY AUX 参考时钟）** | **PHY** `clock-names[1]` `GCC_UFS_PHY_PHY_AUX_CLK`（**163**），`sm8150.dtsi:2121,2124` | **未建模**：不在 `enum sm8150_clock_id`（`sm8150_clock_rpmh.h:126-147`），不在 `board.toml [[clock.gcc_branch]]`（`board.toml:976-1179` 只有 8 个 UFS 分支，无 `0x77090`） | **否（从未 vote）** | GCC CBCR 偏移 **`0x77090`**（mask `BIT(0)`，`drivers/clk/qcom/gcc-sm8150.c:3014-3021`）与 RCG **`0x77094`**（`gcc-sm8150.c:973-986`）均无代码写使能。Linux 由 `qmp_ufs_com_init` `clk_bulk_prepare_enable` 开启（`drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1612,1806-1815`）。真机 ABL 是否遗留开启 **open-item**（需读回 `0x77090` bit 0 及 halt/NOC 位） |
| **`qref` = UFS `CLKREF`（PHY 参考时钟输入分支）** | **PHY** `clock-names[2]` `GCC_UFS_MEM_CLKREF_CLK`（**155**），`sm8150.dtsi:2122,2125` | **未建模**：不在 `enum sm8150_clock_id`，不在 `board.toml [[clock.gcc_branch]]`（注意不要与 USB 的 `gcc_usb3_sec_clkref_clk` `0x8c028` 混淆，`board.toml:1133`） | **否（从未 vote）** | GCC CBCR 偏移 **`0x8c000`**（mask `BIT(0)`，`halt_reg = 0x8c000`，`drivers/clk/qcom/gcc-sm8150.c:2910-2921`），无独立 RCG。Linux 同样由 QMP PHY `clk_bulk_prepare_enable` 开启（`drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1612`）。**这是任务关注的 `CLKREF` 缺口核心：本仓 UFS 初始化前既没有 vote `0x8c000`，也没有读回确认它已开启。** 真机 CBCR 状态 **open-item** |

**关于 “CLKREF / ref_clk” 必须区分的三个概念（核心核对结论）**：

1. **PHY DT `qref` 时钟 = `GCC_UFS_MEM_CLKREF_CLK`（id 155，GCC CBCR `0x8c000` bit 0）**：这是 UFS PHY 的时钟门控分支，属 `sm8150.dtsi` **PHY 节点** 的 `"qref"`（`arch/arm64/boot/dts/qcom/sm8150.dtsi:2122,2125`）。本仓 `clock-rpmh` 没有它的 clock-id，`prepare_clocks` 完全没碰它 —— **确定未由本仓显式 vote/使能**。Linux 在 PHY `power_on` 前的 `qmp_ufs_com_init` 通过 bulk clock enable 开启它（`drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1612`）。
2. **PHY DT `ref_aux` = `GCC_UFS_PHY_PHY_AUX_CLK`（id 163，GCC CBCR `0x77090` bit 0，RCG `0x77094`）**：同属 PHY 节点 `"ref_aux"`，本仓同样**确定未显式 vote/使能**，Linux 也在 `qmp_ufs_com_init` 开启。
3. **控制器 `ref_clk` = `RPMH_CXO_CLK`（id 0）+ 设备侧 ref_clk 输出控制**：
   - 本仓对控制器 `ref_clk` 做了 RPMh `"xo.lvl"` 投票（`SM8150_CLOCK_RPMH_CXO`），即 CXO 参考时钟使能 vote 已实现且已调用（但在 9 个时钟中排第 5，位于 4 个 GCC 分支之后）。XNU `clock-rpmh` 把它的有效速率视为 19.2 MHz（`sm8150_clock_rpmh.c:947`）。
   - Linux 在初始化 `ref_clk` 时还会解析设备参考时钟频率 `ufshcd_parse_dev_ref_clk_freq`（`drivers/ufs/core/ufshcd.c:9262-9263`），并在切 HS gear 前调用 `ufshcd_set_dev_ref_clk` 写设备属性 **`bRefClkFreq`**（`drivers/ufs/core/ufshcd.c:8810-8814`）——本仓从未设置 `bRefClkFreq`。
   - Qcom 主机侧还有 **设备 ref_clk 输出使能控制** `REG_UFS_CFG1` 的 **`BIT(26)`**（`dev_ref_clk_en_mask`，`drivers/ufs/host/ufs-qcom.c:1099-1100`），由 `ufs_qcom_dev_ref_clk_ctrl`（`drivers/ufs/host/ufs-qcom.c:613-665`）操作：该函数在 `pwr_change_notify` PRE_CHANGE 从非 HS 切到 HS 前调用（`drivers/ufs/host/ufs-qcom.c:765-768`）、进入 PWM 时关闭（`:796-799`），或 setup_clocks POST_CHANGE 在 HS 模式开启（`:960-964`）。本仓 `ufs_select_unipro_mode`/`ufs_phy_init_sequence` 只 RMW `CFG1` 的 bit 0（`QUNIPRO_SEL`）和 bit 1（`UFS_PHY_SOFT_RESET`），**从不触碰 `CFG1` bit 26**（保留复位/bootloader 原值，**open-item**；是否需要它取决于本机 ref_clk 布线是由外部 CXO 还是控制器 ref_clk 输出供给，需真机/原理图或读寄存器确认）。

### 2.5 Linux 参照下哪些 clock 是硬必需 & 最小 PHY 状态机

**Linux 上电/时钟顺序基准**（`ufshcd_init` → `ufshcd_hba_init` → `ufshcd_init_clocks`/`setup_clocks` → `ufshcd_hba_enable`/`link_startup`）：
1. `ufshcd_init` 调 `ufshcd_hba_init`（`drivers/ufs/core/ufshcd.c:10407` → `:9317`）：先 HBA `vdd-hba` vreg（`:9328,9332`）→ `ufshcd_init_clocks`（`:9336` → `:9235-9276`：`devm_clk_get` 获取每个 DT `clock-name`，任何获取失败即 `goto out` 返回错误 `:9249-9255`；并对 `max_freq != 0` 的时钟执行 **`clk_set_rate(clki->clk, clki->max_freq)`** `:9265-9274`，`max_freq` 来自 `freq-table-hz` 最大值 `drivers/ufs/host/ufshcd-pltfrm.c:79-92`，即 `core_clk`/`core_clk_unipro`/`ice_core_clk` 均为 **300 MHz**）→ `ufshcd_setup_clocks(hba, true)`（`:9343` → `:9152-9197`：PRE_CHANGE vops → 对列表全部时钟 `clk_prepare_enable` 并在任一失败时回滚禁用 `:9179-9197` → POST_CHANGE）→ 设备 vreg（`vcc`/`vccq`/`vccq2` 等，`:9347-9353`）→ `variant_hba_init`（`:9355` → Qcom `ufs_qcom_init` `drivers/ufs/host/ufs-qcom.c:1044-1129`）。
2. `ufshcd_init` 随后读 `CAPABILITIES`（`:10412`）、`VERSION`（`:10417`）、设 DMA mask（`:10422`）、分配 host memory（`:10429`）并配置 LRB（`:10436`），清 `IS` 写 `IE = 0`（`:10488-10490`）后注册 IRQ（`:10498`），设备复位（`:10543`）后 `ufshcd_hba_enable`（`:10548` → `:4878` → `ufshcd_hba_execute_hce` `:4823-4875`：PRE_CHANGE notify `:4836` → HCE=1 → 1000 µs → 轮询 HCE）。Qcom 的 `hce_enable_notify` PRE_CHANGE（`drivers/ufs/host/ufs-qcom.c:418-436`）执行 `ufs_qcom_power_up_sequence`（`host_reset` + `phy_init` + `phy_set_mode_ext` + `phy_power_on` + `select_unipro_mode`，`drivers/ufs/host/ufs-qcom.c:344-393`）并在 **PHY 初始化完成后** 调 `ufs_qcom_enable_lane_clks`（`drivers/ufs/host/ufs-qcom.c:430-435`）。
3. `probe_hba`（经 async scan `drivers/ufs/core/ufshcd.c:8909`）→ `ufshcd_device_init` → `ufshcd_link_startup`（`:8737` → `:4968-5045`），link startup 内发 `DME_LINK_STARTUP`（`:4985`）并查 `DEVICE_PRESENT`（`:4988`），末尾 `make_hba_operational`（`:5041`）。

**据此判断硬必需时钟**：
- **控制器寄存器 MMIO/复位可访问的硬必需**：`core_clk`（`GCC_UFS_PHY_AXI_CLK`）和 `iface_clk`（`GCC_UFS_PHY_AHB_CLK`）——没有 AXI/AHB 时钟，读 `CAPABILITIES`/`HCE`/`HCS` 就会总线错误或读到无效值。`bus_aggr_clk` 是 NoC 聚合 AXI 总线时钟（`bus_aggr_clk` DT 项），Linux 一并作为必需列表项使能（`ufshcd.c:9249-9255` 任一 `devm_clk_get` 失败即中止）。
- **UniPro/link 活动硬必需**：`core_clk_unipro`（`GCC_UFS_PHY_UNIPRO_CORE_CLK`，Linux 标 `keep_link_active`）和 `ref_clk`（`RPMH_CXO_CLK` CXO 参考，标 `keep_link_active`）。
- **PHY 模拟/串行链路工作硬必需（Linux 放在 PHY `qmp_ufs_com_init` 批量开启）**：PHY 节点的 `ref`（`RPMH_CXO_CLK`）、**`ref_aux`（`GCC_UFS_PHY_PHY_AUX_CLK`）**、**`qref`（`GCC_UFS_MEM_CLKREF_CLK`，即 `CLKREF`）** 三个时钟全部在 `clk_bulk_prepare_enable(qmp->num_clks, qmp->clks)`（`drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1612`）中一次性开启（`devm_clk_bulk_get_all` 把 DT `clocks` 全部纳入 bulk，`:1806-1815`），任一失败 PHY 初始化即中止并回滚 regulator。因此在 Linux 模型里 **`ref_aux` 和 `qref` 不是可选项，而是 PHY power-on 前的硬前置**。
- **lane symbol 时钟（`tx/rx_lane*_sync_clk`）**：源是 PHY PLL 输出，Linux 在 `setup_clocks` 列表循环和 `power_up_sequence` 后的 `enable_lane_clks` 都确保其开启（`drivers/ufs/host/ufs-qcom.c:430-435`）。
- **ICE `ice_core_clk`**：仅 ICE 加密引擎使用（Linux 在 `hce_enable_notify` POST_CHANGE 做 `ufs_qcom_ice_enable` `drivers/ufs/host/ufs-qcom.c:441`）；本仓不做 ICE 加解密，纯逻辑上非最小必需，但当前代码已 vote 其分支，关闭它不是本卡动作，列为优化/风险说明（若保留使能，应确认其 RCG 频率合法）。

**PHY 最小状态机步骤（Linux `phy_power_on` → `qmp_ufs_enable` 完整链）**：
1. 前置电源：PHY regulator `vdda-phy`、`vdda-pll` bulk enable（`drivers/phy/qualcomm/phy-qcom-qmp-ufs.c:1606`，电源轨名 `:1049-1050`）与 UFS PHY GDSC 已由 genpd 打开（`arch/arm64/boot/dts/qcom/sm8150.dtsi:2127`）。
2. PHY clocks bulk enable：`ref`/`ref_aux`/`qref`（`phy-qcom-qmp-ufs.c:1612`），失败回滚 regulators（`:1620-1623`）。
3. PCS `POWER_DOWN_CONTROL` 置 `SW_PWRDN`（`:1616`）——写表期间保持 PCS 掉电。
4. 写寄存器表：serdes → lane0/1 tx/rx → pcs → 按 `submode`/max gear 选 HS overlay（`qmp_ufs_init_registers` `phy-qcom-qmp-ufs.c:1581-1594`，由 `qmp_ufs_power_on` 在 `:1689` 调用）。
5. 复位释放：先 `reset_control_deassert`（`:1691`），对 `!no_pcs_sw_reset` 清 PCS `SW_RESET`（`:1696-1697`）。（sm8150 `no_pcs_sw_reset` 为 0，而 `ufs_reset` 指针在 `no_pcs_sw_reset` 为假时未获取即为 NULL，`reset_control_deassert(NULL)` 在 Linux reset core 为 no-op；真正 PHY soft reset 由主机 `CFG1` bit 1 路径控制。）
6. 启动 SerDes：`QPHY_START_CTRL` 置 `SERDES_START`（`:1700`）。
7. 轮询 `PCS_READY`：间隔 `200` µs，总超时 `10000` µs（`:1702-1704`，宏 `PHY_INIT_COMPLETE_TIMEOUT` 在 `:38`），超时返回错误（`:1705-1708`）。
8. 之后主机侧做 `select_unipro_mode`（`drivers/ufs/host/ufs-qcom.c:391`）→ lane clks enable（`:435`）→ HCE enable → link startup。

---

## 3. GIC 未就绪 / 早期环境的约束与最小上电提案（仅文本）

### 3.1 当前 polled 路径在 GIC 中断未配置时是否自洽？

**控制器协议侧：是自洽的（纯寄存器轮询，不依赖 UFS 中断或 GIC 配置）。**
- 门铃等待 `ufs_wait_doorbell`（`drivers/soc/sm8150/ufs/src/sm8150_ufs_backend.c:768-791`）只做 `ufs_ctrl_read(REG_DOORBELL)`（MMIO 读 `0x58`）+ `ufs_delay`（调用 `hw.delay_us`）循环；`ufs_poll_bits`（`:176-200`，供 HCE 禁用和 UIC ready 使用）与 `ufs_uic_link_startup` 的 `IS` 完成轮询（`:498-510`）同样只读 `IS`/`HCS` MMIO 寄存器并调 `delay_us`。
- 中断显式关闭：`IE` 被写为 `0`（`:551`），UTRD DW0 `interrupt` 位为 0（`:843-844`）。没有调用 Linux/XNU 的 `request_irq`、IOKit interrupt workloop、信号量/completion wait 或 UFS 中断回调；`IS` 只是读寄存器并做 W1C 确认（`:515,741`），不触发异常向量。

**延迟回调与映射侧：取决于调用上下文，不是无条件无 timer 依赖。**
- UFS 模块本身**从不直接调用任何 timer 函数**，只调注入的 `hw.delay_us`。XNU glue 中该回调是 `xnu_delay_us`（`drivers/soc/sm8150/ufs/src/sm8150_ufs_xnu_glue.c:73-81`）：仅检查 `microseconds <= 0x7fffffff` 后调用 XNU 核心函数 `delay((int)microseconds)`。
- pinned XNU `delay()`（`osfmk/kern/clock.c:1632-1636`）→ `delay_for_interval`（`osfmk/kern/clock.c:1604-1614`，先用 `clock_interval_to_absolutetime_interval` 换算绝对时间，再加 `mach_absolute_time()`）→ `_clock_delay_until_deadline` → `_clock_delay_until_deadline_with_leeway`（`osfmk/kern/clock.c:1575-1601`）。关键分支在 `clock.c:1584-1587`：
  ```c
  if (ml_delay_should_spin(interval) ||
      get_preemption_level() != 0 ||
      ml_get_interrupts_enabled() == FALSE) {
      machine_delay_until(interval, deadline);   /* 纯忙等自旋 */
  } else {
      /* clock.c:1594-1598：assert_wait_deadline(... clock_delay_until ...) 线程睡眠 */
  }
  ```
- `ml_delay_should_spin` 在 arm64 上检查当前 CPU `cpu_idle_latency`：若 `cpu_idle_latency == 0`（early boot 尚未测出 idle 延迟）返回 `FALSE`（`osfmk/arm64/machine_routines.c:2663-2675`）。
- **推论**：
  - 当 **中断关闭（`ml_get_interrupts_enabled() == FALSE`）或 `get_preemption_level() != 0`**（例如 `arm_init` bringup 阶段，`core/0001` 钩子里 CPU 中断未开），`delay()` 走 `machine_delay_until` 忙等分支，只读 ARM generic timer 计数器，**完全不依赖 GIC 或时钟中断投递**，自洽（timebase 在 `arm_init` 钩子前已由 `cpu_timebase_init(TRUE)` 初始化，见 `drivers/board/raphael/bringup/src/raphael_xnu_glue.c:14-16`）。
  - 但在当前 UFS 实际调用点 `bsd_init`（`inittodr(0)` 之后，`core/0003` patch `:297-310`）：CPU 通常已开中断且可抢占（`get_preemption_level() == 0`），若 `cpu_idle_latency` 仍为 0 则 `ml_delay_should_spin` 返回 `FALSE` → `delay()` 会走 **`assert_wait_deadline` 睡眠到 `clock_delay_until`** 分支。这要求 XNU 的系统时钟 deadline 唤醒链（timer ISR / 时钟唤醒源）已能正常唤醒线程；若 GIC 定时器 PPI 尚未配置/使能，**`delay()` 有睡过去不唤醒导致 UFS 初始化挂死的风险**（open-item：取决于 `bsd_init` 到达 UFS root mount 时 GIC timer PPI 的实际状态）。若 `cpu_idle_latency` 已被设置且大于对应 `interval`（如 200 µs/1000 µs），则 `ml_delay_should_spin` 为 `TRUE` 走自旋。
  - 另一个约束是 UFS polled 超时循环用的是**固定次数计数循环**（如 `CMD_COMPLETE_POLL_COUNT = 1000` 次 × `1000 µs` `delay`），而不是比较墙上时钟 `deadline`；只要每次 `delay_us` 真实等待了对应时长且能返回，次数上限就有效，不调用未初始化的 timer 函数指针。
- **MMIO / DMA 分配前提**：`ml_io_map`（`osfmk/arm64/machine_routines.c:1788-1794` 调 `io_map(phys, size, VM_WIMG_IO, ...)`）在 `bsd_init` 早已可用（甚至在 `arm_init` `arm_vm_init()` 后也可用，见 `drivers/board/raphael/bringup/src/raphael_xnu_glue.c:9-13` 与 `osfmk/arm/io_map.c:88-135` 早期映射路径）。`IOMallocContiguous` 使用全局 `gIOMallocContiguousEntriesLock` 队列与 `IOMallocType`（pinned `iokit/Kernel/IOLib.cpp:860-900`），依赖 `IOLibInit()` 已运行（`drivers/soc/sm8150/ufs/src/sm8150_ufs_xnu_glue.c:12` 注释说明 `IOLibInit()` 在 `bsd_init` 前运行）；若在 `arm_init` 过早调用 `IOMallocContiguous` 则 lock/allocator 未就绪 —— 所以**当前放在 `bsd_init` 做 UFS root init 的位置对 DMA 分配是合适的，不要为了避开 GIC 而把 `IOMallocContiguous` 提前到 `arm_init`**。若未来要在 GIC 就绪前测 UFS link，可在 `bsd_init` 当前位置用纯 `mach_absolute_time()` 忙等的 `delay_us` glue 变体验证（替代可能走线程睡眠的 `delay()`），DMA 仍在 `bsd_init` 分配。

---

### 3.2 推荐的 M1 只读根挂载最小上电提案（仅文本，不在本卡落代码）

**目标与原则**：服务 M1 Gate 的 **UFS + 只读 HFS+ 根挂载**（`docs/PRE-MORTEM.md:74` D1），优先保证**只读、可失败、无盲重试、无无依据延时**；先只读探测/读回确认电源与时钟现状，再补齐有 pinned 证据的最小上电缺口。所有延时/超时均引用已有 `[ufs]` 宏或 pinned Linux 常量，不发明新数值。

#### A. 最小推荐调用顺序与精确插入点

下面给出一条推荐的完整调用顺序（方括号标注对应 `tests/test_ufs_init_sequence_model.py` 中 `PROPOSED_DEPS` 的步骤名）：

1. **`map_mmio`**（已有，保持）：`root_mount_internal` 在 `sm8150_ufs_root.c:163-171` 映射控制器（`0x1d84000`/`0x2500`）、PHY（`0x1d87000`/`0x1000`）、GCC（`0x100000`/`0x1f0000`）三个窗口。XNU glue `xnu_map_mmio` 通过 `ml_io_map` 映射（`sm8150_ufs_xnu_glue.c:47-71`）。失败返回根状态码 **1**（`sm8150_ufs_root.c:167`）。
2. **进入 M1 只读路径而非 RW 路径**（后续任务改 glue 入口选择，非本卡改动）：
   - 插入点：`raphael_kernel_mount_root()` 中 `sm8150_ufs_xnu_glue.c:251`，M1 只读目标应调用 **`sm8150_ufs_root_mount(&ops)`**（`sm8150_ufs_root.c:221-224`）而非 `sm8150_ufs_root_mount_read_write`。这样 `read_write = false`，跳过 `sm8150_ufs_unlock_root_writes`（`sm8150_ufs_root.c:203-209`）与 `set_writable(true)`（`sm8150_ufs_root.c:72-77`），走 `sm8150_ufs_mount_root_read_only()`（`sm8150_ufs.c:527-554`，传 `read_only = true`）→ `raphael_xnu_mount_hfs_root(..., read_only=1)`，保持 `MNT_RDONLY`（`core/0005` patch `:158-170,262` 对 `read_only=1` 完全兼容，无需再改补丁；`core/0003` 原始逻辑本身就是只读）。
   - 该步骤不需要在 power-on 早期执行，位置在 backend init 成功后（`[mount_ro]`），失败返回根状态码 **4**（`sm8150_ufs_root.c:214`）。
3. **GDSC 与电源轨先只读核对（`[gdsc_power]`、`[regulator_rails]`；GLUE/后续任务，先读后写）**：
   - 插入点：在 `sm8150_ufs_prepare_clocks()` 之前（即 `sm8150_ufs_root.c:173` 之前），或封装为后续经 `power_on` 扩展回调在 backend init 前调用（见下条 `power_on` 接线提案）。
   - **第一步只读读回（强烈建议作为 `T-M1-16` retry-10 后真机取证的第一批日志，无写风险）**：读取 GCC 基址 `0x100000` 映射窗口内偏移：
     - `UFS_PHY_GDSC` 的 GDSCR 偏移 `0x77004`（来源 `drivers/clk/qcom/gcc-sm8150.c:3443`）：测试 bit 31 `PWR_ON_MASK`（`0x80000000`，`drivers/clk/qcom/gdsc.c:20,88`）是否为 1；
     - 所有相关 CBCR 偏移 `0x77010, 0x770c0, 0x77014, 0x77058, 0x77018, 0x7701c, 0x770ac, 0x7705c, 0x77090, 0x8c000` 的 bit 0 与 `CBCR_CLK_OFF` bit 31（`0x80000000`，`sm8150_clock_rpmh.h:83`）；
     - RCG `CMD_RCGR`/`CFG_RCGR`：`core_clk` RCG `0x77020`（CFG 在 `+0x4` = `0x77024`，偏移关系 `SM8150_CLOCK_RCG_CFG_REG = 0x4` 见 `sm8150_clock_rpmh.h:89`）、`unipro` RCG `0x77078`（CFG `0x7707c`）、`phy_aux` RCG `0x77094`（CFG `0x77098`，`drivers/clk/qcom/gcc-sm8150.c:974`）；
     - 控制器侧只读 `HCE`（`0x34`）、`HCS`（`0x30`）、`CAPABILITIES`（`0x00`）、`VENDOR_CFG1`（`0xdc`，看 bit 26 `dev_ref_clk_en_mask` 当前值）、`VENDOR_HW_VERSION`（`0xe4`）。
   - **若 GDSC 已 ON（bit 31 = 1）**：记录事实并直接继续，不做多余开关。**若 GDSC 为 OFF**：需要先实现有 pinned 来源的 GDSC power-on 序列（`drivers/clk/qcom/gdsc.c:259` `gdsc_enable` 流程：写 GDSCR enable 位/状态轮询 —— 具体写位与超时宏需从 pinned `drivers/clk/qcom/gdsc.c:259` 及 `gdsc.h` 另行逐行取证，本报告不臆造未核对的 bit 宏数值）。这属于**后续独立 glue/GDSC 任务**（不能塞进 portable UFS core 硬写寄存器），建议通过给 `sm8150_ufs_root_ops` 增加 `power_on`（或 `prepare_power`）回调并转发到 `root_state.hw.power_on`（替换 `sm8150_ufs_root.c:181` 的 `NULL`）接入；`sm8150_ufs_backend_init` 已有的 `power_on` 调用点在 `sm8150_ufs_backend.c:631-634`（位于所有 MMIO/参数检查之后、`ufs_reset_sequence` 之前），返回非零时 backend 返回 **`SM8150_UFS_BACKEND_ERR_RESET`**，根路径映射为返回码 **3**（`sm8150_ufs_root.c:199-202`），不重试。
   - **PMIC 电源轨（`vdda-phy` `pm8150_l5`、`vdda-pll` `pm8150l_l3`、`vcc` `pm8150_l10`、`vccq2` `pm8150_s4`、`ref-clk` `pm8150_l9`）**：由 SPMI/PMIC regulator 驱动控制（Linux QMP 在 `phy-qcom-qmp-ufs.c:1606` 开启 `vdda-phy`/`vdda-pll`；电压 2.95–2.96 V 等参数见 `xiaomi-sm8150-common.dtsi:431-450`）。若真机只读确认这些轨已由 ABL 上电且电压正确，M1 不重复写 PMIC LDO；若未上电，属**后续独立 PMIC regulator glue 任务**（复用已有 SPMI arbiter 模块，需先核对 `board.toml` PMIC 通道事实）。不盲写、不盲等。
4. **CXO / `ref_clk` RPMh vote 与核心 RCG 频率设置（`[cxo_vote]` → `[core_rcg_rate]`）**（复用现有 portable `clock-rpmh` 模块，插入点：扩展 `sm8150_ufs_prepare_clocks` 或在 `sm8150_ufs_root.c:173` 前由新的 preparer 调用）：
   - **先 vote `SM8150_CLOCK_RPMH_CXO`**（`sm8150_clock_enable(SM8150_CLOCK_RPMH_CXO)`）：复用 `clock-rpmh` 已有的 `rpmh_clock_apply`（`sm8150_clock_rpmh.c:843-847`），走 RPMh `"xo.lvl"` 同步 ACTIVE vote（超时/完成等待由 `rpmh_send` 后端处理，失败返回 `SM8150_CLOCK_RPMH_ERR_TRANSPORT` 并立即向上返回，不重试）。把 CXO 放在 GCC UFS 分支之前，保证后续 RCG 源参考时钟已有效（Linux `ref_clk` 标 `keep_link_active` 并在初始化早期 prepare，`drivers/ufs/core/ufshcd.c:9262-9263,9152`）。对应根路径失败码：若放在 `sm8150_ufs_root.c:173` 的时钟准备阶段内，沿用根返回码 **2**（`sm8150_ufs_root.c:174`）。
   - **配置 RCG 频率 `sm8150_clock_set_rate`**（已有 portable API，`sm8150_clock_rpmh.c:890-923` 已实现 RCG CFG 写入 + `CMD_UPDATE` 轮询，上限 `500` 次 × `1` µs = `500` µs，`sm8150_clock_rpmh.h:97,99` `SM8150_CLOCK_RCG_UPDATE_COUNT`/`SM8150_CLOCK_DELAY_US`，来源 `clk-rcg2.c:123-135`）：
     - `SM8150_CLOCK_GCC_UFS_PHY_AXI` 与 `SM8150_CLOCK_GCC_AGGRE_UFS_PHY_AXI` 的 RCG `0x77020`：调用 `sm8150_clock_set_rate(SM8150_CLOCK_GCC_UFS_PHY_AXI, 300000000)`（300 MHz 来源：`arch/arm64/boot/dts/qcom/sm8150.dtsi:2103` `freq-table-hz` max，且已存在于 `sm8150_clock_rpmh_facts.h:192` `SM8150_CLOCK_RATE_UFS_PHY_AXI_4_FREQ_HZ`；`set_rate` 用 `qcom_find_freq` CEIL 查找表项，`sm8150_clock_rpmh.c:769-779`）；
     - `SM8150_CLOCK_GCC_UFS_PHY_UNIPRO_CORE` 的 RCG `0x77078`：`sm8150_clock_set_rate(SM8150_CLOCK_GCC_UFS_PHY_UNIPRO_CORE, 300000000)`（`sm8150.dtsi:2106`；表项 `sm8150_clock_rpmh_facts.h:206`）；
     - `set_rate` 必须在对应分支 `sm8150_clock_enable` **之前** 调用（对应 Linux `ufshcd_init_clocks` 先 `clk_set_rate` 再 `setup_clocks`，`drivers/ufs/core/ufshcd.c:9265-9274,9336-9343`）。注意 `bus_aggr_clk` 与 `core_clk` 共享 RCG `0x77020`（`board.toml:985,997`），先配 RCG 再开两个 CBCR 分支即可同时生效。`set_rate` 失败（`ERR_TIMEOUT`/`ERR_TRANSPORT`）直接返回，映射根返回码 **2**。
     - `ice_core_clk`：M1 最小路径**不需要使用 ICE**，但为减少变更面可以保留在 `clock_enable` 列表中并同样显式 `set_rate` 300 MHz（DTS max `sm8150.dtsi:2111`、表项 `sm8150_clock_rpmh_facts.h:206`），避免让未配置的 RCG 频率处于未知值；不在本提案中新增关闭逻辑。
5. **核心控制器时钟 vote 与 PHY AUX/CLKREF 时钟 vote（`[core_clock_vote]`、`[phy_aux_clkref_vote]`）**：
   - 核心控制器时钟（复用现有 `clock-rpmh`）：`sm8150_clock_enable` 按序使能 `GCC_UFS_PHY_AXI`、`GCC_AGGRE_UFS_PHY_AXI`、`GCC_UFS_PHY_AHB`、`GCC_UFS_PHY_UNIPRO_CORE`（对应现有 `ufs_clock_sequence` 中前 4 个 `sm8150_ufs.c:54-57`）。沿用 `branch_wait` 的 200×1 µs 上限（`sm8150_clock_rpmh.c:644-687`），失败返回 `SM8150_UFS_ERR_CLOCK` → 根返回码 **2**（`sm8150_ufs.c:218-220`，`sm8150_ufs_root.c:174`）。
   - **PHY `ref_aux` 与 `qref`（`CLKREF`）补齐 vote —— 属于后续独立 `clock-rpmh` 扩展任务，不能靠 UFS 模块乱写 GCC 寄存器绕过归属规则**（AGENTS §4.4/§5 单一事实来源）：
     - 最小改动范围（后续任务做，本卡仅提案）：在 `board.toml` `[clock]` 增补两条 `[[clock.gcc_branch]]`：
       * `gcc_ufs_phy_phy_aux_clk`：`enable_reg`/`halt_reg` = `0x77090`、`enable_mask = 0x1`、`halt_check = "halt"`、`hwcg_reg = 0x77090`、`hwcg_bit = 1`、关联 RCG `gcc_ufs_phy_phy_aux_clk_src`（`cmd_rcgr = 0x77094`、`hid_width = 5`、频率表 `9.6/19.2 MHz` —— 分支 CBCR `0x77090` 来源 `drivers/clk/qcom/gcc-sm8150.c:3014-3031`，RCG 来源同文件 `973-986`，频率表来源同文件 `313-316`）；rate 可在 vote 前用 `set_rate` 设为 **19200000 Hz**（`drivers/clk/qcom/gcc-sm8150.c:315`，与 CXO 19.2 MHz 匹配）。
       * `gcc_ufs_mem_clkref_clk`：`enable_reg`/`halt_reg` = `0x8c000`、`enable_mask = 0x1`、`halt_check = "halt"`、`rate_rcg = ""`（无 RCG）—— 来源 `drivers/clk/qcom/gcc-sm8150.c:2910-2921`。
       同步扩展 `enum sm8150_clock_id`（`sm8150_clock_rpmh.h:126-147`）、生成的 `sm8150_clock_rpmh_facts.h` 与对应同步测试；`branch_wait`/`sm8150_clock_enable`/`set_rate` 无需新写状态机，直接复用现有 portable 逻辑。注意：`branch_for` 目前限制 `id > SM8150_CLOCK_GCC_CPUSS_RBCPR` 返回 NULL（`sm8150_clock_rpmh.c:752-757`），新增 clock enum 若排在后面需同步检查该边界（在后续任务内处理并加主机测试）。
     - 在 PHY 表写入（`ufs_phy_init_sequence` 起点 `sm8150_ufs_backend.c:225`）**之前**完成这两个 vote。vote 失败返回 `ERR_CLOCK` / 根返回码 **2**。
     - **lane symbol clocks**（`tx_lane0_sync_clk`、`rx_lane0_sync_clk`、`rx_lane1_sync_clk`）可保留在核心时钟一起提前 enable（与 Linux `setup_clocks` 列表循环 `drivers/ufs/core/ufshcd.c:9168-9193` 一致，且当前 `halt_check = skip` 不会卡 halt），或在 PHY `PCS_READY` 成功后按 Linux `enable_lane_clks` 位置补一次 `sm8150_clock_enable`（`sm8150_clock_enable` 对已使能位幂等：`mmio_update_bits` 若新值等于旧值直接返回 OK，`sm8150_clock_rpmh.c:588-603`）。本提案采用**提前随核心控制器时钟 vote 一次**以保持最小变更，但必须先完成 CXO vote 和 RCG `set_rate`（`[core_clock_vote]` 覆盖这 3 个 symbol 分支，或单列 `[lane_symbol_vote]` 排在 `unipro_mode` 后 —— 模型 `PROPOSED_DEPS` 将 `lane_symbol_vote` 放在 `unipro_mode` 后、`hce_enable` 前，更贴合 `ufs-qcom.c:430-435` 的 PLL 源约束，且两种拓扑都被模型互验覆盖）。
6. **核心复位 `core_reset` 与可选的 PHY soft-reset 先断言（后续增量，可选）**（`[core_reset]`）：
   - 现有 `ufs_reset_sequence`（`sm8150_ufs_backend.c:366-385`）对 GCC `0x77000` bit 0 assert/deassert + `200` µs / `1000` µs 延时保持不变（插入点在 backend init 内 `power_on` 之后 `phy_init` 之前，`sm8150_ufs_backend.c:635`）。失败返回 `SM8150_UFS_BACKEND_ERR_RESET`/`ERR_DELAY`（宏值在 `sm8150_ufs_backend.h:267-283`），根返回码 **3**。
   - 可选后续对齐 Linux 项（**单独立项单变量验证，不与最小必需改动混在一批**）：在 `ufs_reset_sequence` 释放复位后或 `ufs_phy_init_sequence` 写表前补一次 `VENDOR_CFG1` bit 1 `UFS_PHY_SOFT_RESET` 断言（来源 `drivers/ufs/host/ufs-qcom.h:149-158`），保持 `1000` µs（来源 `drivers/ufs/host/ufs-qcom.c:981-982`）后再由现有 `:307-319` 释放并等 `1000` µs（`drivers/ufs/host/ufs-qcom.c:994-997`）。本提案的最小路径先沿用现有 reset 序列，把 soft-reset 预断言列为条件触发项（当 PCS_READY/link startup 超时取证显示 PHY 未干净复位时再启用）。
7. **PHY 初始化 `phy_init` 与 `unipro_mode`**（已有代码，`sm8150_ufs_backend.c:639-646`）：`ufs_phy_init_sequence`（表顺序、PCS_READY 50×200 µs 超时）与 `ufs_select_unipro_mode` 原样复用；失败返回 `ERR_PHY`/`ERR_TIMEOUT`/`ERR_CONTROLLER`，根返回码 **3**。
8. **`read_caps` → `dma_alloc` → `dma_guard_64as`**（已有代码，`sm8150_ufs_backend.c:648-694`）：原样保留 `nutrs`/`nutmrs` 范围检查、`dma_alloc`（`xnu_dma_alloc` 的 `<4G` 复查）、对齐/溢出检查、`CAP_64AS` `<4G` 检查与初始 `dma_flush`；失败返回 `ERR_DMA`/`ERR_CONFIG`/`ERR_CONTROLLER`，根返回码 **3**。
9. **`hce_enable` → `link_startup` → `make_operational`**（已有代码，`sm8150_ufs_backend.c:696-716`）：HCE 已有上限（4 次尝试 × 内层 51 次读、1000 µs 延时/间隔，上限来源 `backend.h:154-159` 与 `drivers/ufs/core/ufshcd.c:4823-4875,8953`）；`DME_LINK_STARTUP` 单次发送并查 `UIC_ARG2` result 与 `DEVICE_PRESENT`（超时 `1000 × 500 µs = 500 ms`）；`make_operational` 写 `IE=0`、UTRL/UTMRL 基址、检查 HCS `0xE`、置 run/stop 并回读 UTRLBA。**在 `make_operational` 后、LBA 读之前**建议补充下列第 10 步的轻量设备就绪门（若首轮真机实测当前直接 READ(10) 已成功且稳定，可单变量对比验证该步是否为必需）。
10. **建议的最小设备就绪门 `device_init`（后续独立任务，仅在 `make_operational` 之后、`state->initialized = 1u` 之前插入，即 `sm8150_ufs_backend.c:710-717` 之间）**：
    - **为什么插在这里**：NOP OUT 与 QUERY flag UPIU 使用 UTP transfer descriptor（UTRD/UCD + doorbell slot 0），因此需要 `UTRLBA`/`UTRLRSR=1` 已编程（Linux 也在 `link_startup` 末尾 `make_hba_operational` 后才 `verify_dev_init`/`complete_dev_init`，`drivers/ufs/core/ufshcd.c:5041,8756-8764`）。放在 `state->initialized = 1u` 之前还能自动落入 T-M2-20 已有的 post-alloc 失败 `dma_free` 清理分支，失败向根返回 **3**，不泄漏 DMA，也不允许 LBA 读提前发生。模型 `PROPOSED_DEPS` 精确建模了这一插入点与依赖（`device_init` 依赖 `make_operational`，`lba_read` 依赖 `device_init`）。
    - **内容（单次、不重试、超时来源精确）**：
      a. **单次 NOP OUT**（UPIU `transaction_code = UPIU_TRANSACTION_NOP_OUT = 0x00`，`include/ufs/ufs.h:84`）：用现有 UTP slot 0 + `DOORBELL` 轮询机制发送，超时用 pinned Linux `NOP_OUT_TIMEOUT = 50`（ms，`drivers/ufs/core/ufshcd.c:60-61`）。轮询间隔复用现有 `SM8150_UFS_CMD_COMPLETE_POLL_INTERVAL_US = 1000` µs（派生次数 = `50*1000/1000 = 50` 次）；**不采用** Linux 的 `NOP_OUT_RETRIES = 10`（`drivers/ufs/core/ufshcd.c:59`），遵守本仓“无重试/失败立即返回”规则。失败返回 `SM8150_UFS_BACKEND_ERR_TIMEOUT`（超时）或 `SM8150_UFS_BACKEND_ERR_TRANSPORT`（OCS/响应失败，复用 `ufs_finish_transfer` 的 OCS/状态检查，NOP 无 PRDT 数据，`PRDT length = 0`、`data_direction = NO_DATA_TRANSFER` 可参照 `sm8150_ufs_backend.c:981-1037` 的 flush chunk 构造）。
      b. **设置 `fDeviceInit` flag**（单次 QUERY UPIU，常量均已在 pinned 源码核对）：UPIU header 字节 0 `transaction_code = UPIU_TRANSACTION_QUERY_REQ = 0x16`（`include/ufs/ufs.h:88`），字节 5 `query_function = UPIU_QUERY_FUNC_STANDARD_WRITE_REQUEST = 0x81`（`include/ufs/ufs.h:127`；Linux `ufshcd_query_flag` 对 `SET_FLAG` 设置该值见 `drivers/ufs/core/ufshcd.c:3393-3397`，header 字节 5 为 `tm_function`/`query_function` 联合体字段 `include/uapi/scsi/scsi_bsg_ufs.h:83-86`）；query 请求体从 UPIU **字节 12（DW3）** 开始（`utp_upiu_header` 为 12 字节、`utp_upiu_req` 的 union 紧跟其后，`include/uapi/scsi/scsi_bsg_ufs.h:163-170`），`struct utp_upiu_query` 字段（`include/uapi/scsi/scsi_bsg_ufs.h:108-116`）依次填：`opcode = UPIU_QUERY_OPCODE_SET_FLAG = 0x6`（`include/ufs/ufs.h:444`）、`idn = QUERY_FLAG_IDN_FDEVICEINIT = 0x01`（`include/ufs/ufs.h:132`）、`index = 0`、`selector = 0`、`reserved_osf = 0`、`length = 0`、`value = 0`（`value` 位于 UPIU 字节 20–23 BE32）。UTRD 用 `data_direction = NO_DATA_TRANSFER`、PRDT 长度 0（参照 `sm8150_ufs_backend.c:1002-1010` 构造方式）。单次命令完成等待超时用 pinned `QUERY_REQ_TIMEOUT = 1500` ms（`drivers/ufs/core/ufshcd.c:65-66`；`ufshcd_query_flag` 默认 `timeout = QUERY_REQ_TIMEOUT` 见 `drivers/ufs/core/ufshcd.c:3383`），间隔沿用 `1000` µs，响应校验 `rsp_upiu[0] == UPIU_TRANSACTION_QUERY_RSP (0x36)`（`include/ufs/ufs.h:98`）及 OCS/response/status（复用 `sm8150_ufs_backend.c:747-755` 检查，事务码改为按 UTRD 类型传入期望值的变体），失败返回 `ERR_TIMEOUT`/`ERR_TRANSPORT`。
      c. **轮询 `fDeviceInit` 清 0**：每次循环发单次 `READ_FLAG`（`UPIU_QUERY_OPCODE_READ_FLAG = 0x5`，`include/ufs/ufs.h:443`）QUERY UPIU，字节 5 `query_function = UPIU_QUERY_FUNC_STANDARD_READ_REQUEST = 0x01`（`include/ufs/ufs.h:126`，对应 `drivers/ufs/core/ufshcd.c:3398-3399`），其余 header/query 字段同 b；从响应的 `value` 字段（UPIU 字节 20–23 BE32，对应 Linux `response->upiu_res.value`）取 `be32 & MASK_QUERY_UPIU_FLAG_LOC (0xff) & 0x1`（宏定义 `drivers/ufs/core/ufshcd.c:87`，提取逻辑 `drivers/ufs/core/ufshcd.c:3425-3427`）得到 `flag_res`，直到 `flag_res == 0`（Linux 轮询判断 `drivers/ufs/core/ufshcd.c:4712-4720`）；每次间隔 `500` µs（来源 `drivers/ufs/core/ufshcd.c:4719` `usleep_range(500, 1000)` 下界），总预算 `FDEVICEINIT_TIMEOUT_MS = 1500` ms（来源 `drivers/ufs/core/ufshcd.c:101-102`），固定最大轮询次数 = `1500 * 1000 / 500 = 3000` 次（算术推导，与现有 `backend.h:170-179` 派生宏风格一致），每次 READ_FLAG 命令自身的 UTP 等待上界同样用 `QUERY_REQ_TIMEOUT = 1500` ms（单次等待、不叠加外层重试循环）。超时未清返回 `SM8150_UFS_BACKEND_ERR_TIMEOUT`（对应 Linux 未清除返回 `-EBUSY` `drivers/ufs/core/ufshcd.c:4726-4731` 映射到本仓现有枚举 `backend.h:277`）。
    - 以上 c 完成后才执行 `state->initialized = 1u`（`sm8150_ufs_backend.c:717`）。
    - **通用 UIC DME_SET/GET（timer/LCC/`bRefClkFreq`/gear 切换）不放入最小第一刀**：它们是更大一块功能（需要实现通用 `DME_GET/SET` UIC 命令 + `SYS1CLK_1US` 计算 + `PA_VS_CORE_CLK_40NS_CYCLES`/`DME_VS_CORE_CLK_CTRL` MIB 值 + `bRefClkFreq` + `config_pwr_mode` 协商），建议单独立项。若设备在 PWM-G1 默认模式下 NOP/`fDeviceInit`/READ(10) 已经能通过（Linux link startup 本身就在 PWM-G1 完成，`drivers/ufs/core/ufshcd.c:5024-5025`），M1 只读根挂载不必先做 HS-G4 gear switch。这直接回答了为什么本提案把“最小设备就绪门”与“完整 gear 协商”分开：**先用已链接的低速链路把只读根挂起来，再按真机证据决定是否加速**，符合 AGENTS 最小机制与不盲配原则。
11. **`lba_read` → `mount_ro`**（已有代码）：`sm8150_ufs_root_read_bytes` → `sm8150_ufs_read_partition`（`sm8150_ufs.c:401-429`）→ polled READ(10)（1000 µs × 1000 次 = 1 s 门铃上限，`backend.h:162-163`，超时 `UTRLCLR` 后返回错误，不重试）→ HFS+ 只读 `vfs_mountroot()`（`sm8150_ufs.c:527-554`）。backend init 失败根返回码 **3**，mount 失败根返回码 **4**（`sm8150_ufs_root.c:198-215`）；`bsd_init` 层维持现有 panic 语义（不进入无限重试 root 循环）。

#### B. 可复用的现有 portable 模块 vs 后续单独立项的 glue/扩展

| 类别 | 内容 |
| --- | --- |
| **可直接复用（本仓已有、无需新状态机）** | `sm8150_clock_enable` / `sm8150_clock_set_rate` / `sm8150_clock_get_rate`（`clock-rpmh`，含 RCG CMD_UPDATE 500×1 µs 上限、branch halt 200×1 µs 上限、RPMh `xo.lvl` 投票）；`ufs_reset_sequence`、`ufs_phy_init_sequence`、`ufs_select_unipro_mode`、`ufs_hce_enable`、`ufs_uic_link_startup`、`ufs_make_operational`（`sm8150_ufs_backend.c`）；`xnu_dma_alloc`/`xnu_dma_free`/`xnu_dma_sync`（`sm8150_ufs_xnu_glue.c`）；只读根路径 `sm8150_ufs_root_mount` / `sm8150_ufs_mount_root_read_only`（`sm8150_ufs_root.c:221`、`sm8150_ufs.c:527`）；`core/0003` 只读 bdevsw/`vfs_mountroot` 绑定（经 `core/0005` 对 `read_only=1` 兼容保留） |
| **后续单独立项的增量（需独立任务卡与主机测试）** | (1) **`clock-rpmh` 时钟表扩展**：新增 `GCC_UFS_PHY_PHY_AUX`（CBCR `0x77090`、RCG `0x77094`）与 `GCC_UFS_MEM_CLKREF`（CBCR `0x8c000`）的 `board.toml`/`facts.h`/enum 同步与 `branch_for` 边界更新（§2.4 出处）；(2) **root ops `power_on`/`prepare_power` 接线或 pre-clock power 检查 glue**：替换 `sm8150_ufs_root.c:181` 的 `power_on = NULL`，并让 `struct sm8150_ufs_root_ops`（`sm8150_ufs_root.h:28-47`）能传递该回调（`power_on` 若走 backend 调用点 `sm8150_ufs_backend.c:631` 位于 `dma_alloc` 前，安全兼容 T-M2-20）；(3) **PMIC/GDSC 真机只读寄存器探针日志 + 必要时的 PMIC LDO / GDSC 开关实现**：先只读读回 `0x77004`、各 CBCR 与 SPMI regulator 状态；GDSC 写序列按 `drivers/clk/qcom/gdsc.c:259` 等 pinned 源码逐项核对后实现，PMIC 写复用已有 SPMI arbiter（不触碰 UFS backend 直接写 SPMI）；(4) **XNU 早期 `delay_us` 纯忙等 glue（仅在确认 `bsd_init` 中 `delay()` 走睡眠分支且 GIC timer 未就绪时启用）**：复用 `mach_absolute_time()` 自旋，时长参数完全沿用现有宏，不加新延时；(5) **NOP OUT + `fDeviceInit` 最小设备就绪门**：插在 `sm8150_ufs_backend.c:710` 与 `:717` 之间（§3.2.A 第 10 步），超时来源 `drivers/ufs/core/ufshcd.c:60-66,101-102,4719`；(6) **后续可选完整枚举/gear/SMMU/中断任务**：DME_GET/SET、`SYS1CLK_1US`（`0xc0`）、`bRefClkFreq`、HS gear power-mode 切换、SMMU `0x300` 映射与 ICE，均不属于 M1 最小首挂的前置强行捆绑项 |

#### C. 与 `T-M2-20` `<4G` / `dma_free` 检查的顺序兼容关系（硬保证）

1. **前置电源/时钟扩展绝不提前持有 DMA**：提案第 3–7 步（GDSC/rail 核对或上电、`CXO` vote、`set_rate`、controller/PHY_AUX/CLKREF vote、reset、PHY init）全部发生在 `dma_alloc`（`sm8150_ufs_backend.c:667`）**之前**。
   - 若放在 `sm8150_ufs_root.c:173` 的 `prepare_clocks` 阶段：失败走 `root_mount_internal` 的返回码 **2**（`sm8150_ufs_root.c:173-175`），此时 `dma_alloc` 尚未调用，不持有 DMA，调用 `dma_free` 次数必须为 **0**。
   - 若放在 backend `power_on` 回调（`sm8150_ufs_backend.c:631-634`）：同样在 `dma_alloc` 之前，失败返回 `ERR_RESET`，`dma_free` 调用 **0** 次。这与 T-M2-20 契约“`dma_alloc` 未成功时不调用 `dma_free`”完全一致。
2. **保持 `CAP_64AS` `<4G` 门控严格在控制器寄存器编程之前生效**：
   - 当前代码顺序为：`dma_alloc`（`:667`）→ VA/PA 对齐与 `UINT64_MAX` 溢出检查（`:672-677`）→ `CAP_64AS` `<4G` 末字节检查（`:678-683`）→ 清 DMA 与 `dma_flush`（`:684-694`）→ HCE enable（`:696`）→ `DME_LINK_STARTUP`（`:703`）→ `ufs_make_operational` 写 `UTRLBA`/`UTMRLBA`（`:710` → `:554-568`）→ `initialized = 1`（`:717`）。任何 descriptor/PRDT 物理地址写入（`ufs_read_chunk:848,857` 等）都在 `initialized` 门控（`:1050`）之后。新增步骤不得把任何 `UTRLBA`/`UTMRLBA`/`UTRLRSR` 写或 UTRD 地址写入移到 `dma_guard_64as` 之前。
   - 新增的 `device_init`（若做）使用 slot 0 UTRD，其地址写（`UTRLBA` 已在 `make_operational` 写）发生在 `dma_guard_64as` 之后，且失败路径在 `initialized` 置位前执行并 `dma_free` 一次（模型 `PROPOSED_DEPS` 与测试 `test_random_sequences_fault_injection_and_dma_bounds` 对 `BACKEND_ALLOC_FAILURE_STEPS` 断言 `dma_free_calls == 1` 已覆盖此不变量）。
   - 不改动 `xnu_dma_alloc` 自身的显式 `<4G` 复查与失败即 `IOFreeContiguous`（`sm8150_ufs_xnu_glue.c:121-137`），不改动 `xnu_dma_free` 的 `IOFreeContiguous(va, (uint64_t)size)` 精确 `size` 匹配（`:147-154`；pinned `iokit/Kernel/IOLib.cpp:903-935` 及 `:915` `assert(size)`），不改动 6 处失败 `dma_free` 回调点（`sm8150_ufs_backend.c:675,681,690,698,705,713`）。
3. **已知生命周期边界（非本卡改动，如实记录）**：正常 `sm8150_ufs_backend_deinit`/`sm8150_ufs_root_deinit` 与 mount/unlock 失败触发的 `root_reset_state()` 只清状态、不释放 DMA（`sm8150_ufs_root.c:32-41,205-215`，`sm8150_ufs_backend.c:721-726`）。本提案的失败发生在单次根挂载尝试期间，失败即 `panic`（`core/0005` patch `:213-217`），不存在反复重试导致多次泄漏 DMA 的路径；本提案不引入重试循环，避免放大这一已知边界。

### 3.3 模型与测试的对应关系（双实现互验）

`tests/test_ufs_init_sequence_model.py` 建立在本报告两条图上：
- `CURRENT_DEPS` + `backend_last_step = "make_operational"`：精确对应当前代码（`map_mmio` → `clock_vote`（9 个控制器时钟一次循环）→ `core_reset` → `phy_init` → `unipro_mode` → `read_caps` → `dma_alloc` → `dma_guard_64as` → `hce_enable` → `link_startup` → `make_operational` → `initialized=1` → `lba_read`/`write_unlock` → `lba_write`/`mount_ro`），其中**不含** `device_init`。
- `PROPOSED_DEPS` + `backend_last_step = "device_init"`：对应 §3.2.A 提案依赖表，含 `gdsc_power`、`regulator_rails`、`cxo_vote`（前置）、`core_rcg_rate`（set_rate 在 enable 前）、`core_clock_vote`、`phy_aux_clkref_vote`（`ref_aux` + `qref`/`CLKREF`）、`unipro_mode` 后的 `lane_symbol_vote`、`device_init`（在 `make_operational` 后、`initialized=1` 前，`lba_read` 前置依赖 `device_init`）。

两套独立实现：`ClosedFormValidator`（纯 frozenset 依赖闭包/子集公式 + 算术边界谓词）与 `ReplayModel`（顺序回放 MMIO 寄存器/GCC CBCR/RCG/GDSCR 状态、DMA 所有权与 `dma_free` 计数、backend init 阶段标志与 `root_reset_state` 回滚）。两者在以下场景断言 `ModelOutcome` 全字段完全相等（`ok`、`completed`、`failed_step`、`error`、`root_status`、`dma_free_calls`、`initialized`、`write_unlocked`、`backend_writable`）：
- 任意 `done` 集合的 `next_executable(done)` 与依赖闭包校验（含 2^10 前缀子集穷举 + 随机闭包子集，并对每个候选下一步做 ReplayModel 扩展执行互验）；
- 合法拓扑序、乱序/缺前置/重复步骤、每一步注入失败与随机故障对、`CAP_64AS` 0/1 与 `<4G` 边界（`0xFFBE0000` 末字节恰为 `0xFFFFFFFF` 通过、+`0x400` 跨界拒绝、溢出与未对齐拒绝、`dma_alloc` 失败不 `dma_free`、post-alloc init 失败恰好 `dma_free` 一次）、UIC 失败码/`DEVICE_PRESENT`/`HCE` 卡死/doorbell 超时/`fDeviceInit` 超时/写白名单失败；
- **4 个变异负例**（均用固定受影响输入，以 `assertNotEqual` 与 `with self.assertRaises(SequenceRejectedError)` 断言差异被捕获）：
  1. `hce_enable` 提前到 clock vote/PHY 前，而变异依赖表误判合法；
  2. 跳过 `link_startup` 与 `device_init` 直接 `lba_read`，变异依赖表误判合法；
  3. `clock_vote` 注入失败但变异模型把失败当成功继续执行 `core_reset`/`phy_init`/`read_caps`；
  4. 移除 `CAP_64AS` `<4G` 门控后，`CAP_64AS=0` + `dma_pa = 4 GiB` 被变异模型放行。
- 同时静态读取本仓源码（用 `Path(__file__).resolve().parents[1]`，不读任何私有或仓库外文件）核对宏值与调用顺序未漂移，包括 `CAP_64AS`、`dma_free` 6 处调用、`root_mount_internal` 中 map → prepare_clocks → init 顺序、`power_on = NULL`、`ufs_clock_sequence` 只含 9 个控制器时钟（无 AUX/CLKREF）、当前 XNU glue `raphael_kernel_mount_root` 调 `sm8150_ufs_root_mount_read_write`。

---

## 4. Open-item 汇总（真机取证清单，未验证不宣称）

以下各项本报告**没有**真机读数证据，需在 `T-M1-16` retry-10 / 后续单次 RAM 实验中只读采集后再下结论（严格走 `tools/device` 设备锁，不手改手机闪存）：

1. **UFS PHY GDSC 当前电源状态**：GCC GDSCR `0x77004` 的 bit 31（`PWR_ON_MASK`）是否为 1（来源 `gcc-sm8150.c:3443`、`gdsc.c:20`）。若 OFF，需单独立项实现 GDSC power-on。
2. **PHY `CLKREF`（`qref` = `GCC_UFS_MEM_CLKREF_CLK`）CBCR `0x8c000` 当前使能状态**：bit 0 是否已被 ABL 打开、`CBCR_CLK_OFF`/NOC FSM 状态（`gcc-sm8150.c:2910-2921`）。本仓代码确定未 vote。
3. **PHY `ref_aux`（`GCC_UFS_PHY_PHY_AUX_CLK`）CBCR `0x77090` 与 RCG `0x77094` 当前状态**：CBCR bit 0 是否已开、RCG 当前频率是否为 19.2 MHz（`gcc-sm8150.c:973-986,3014-3031,313-316`）。本仓代码确定未 vote。
4. **`core_clk`/`bus_aggr` 共享 RCG `0x77020` 与 `unipro` RCG `0x77078` 当前频率**：`CFG_RCGR`（`+4`）与父源频率，是否落在 DTS `37500000..300000000` 区间（`sm8150.dtsi:2103,2106`）；若默认停在 19.2 MHz，则低于 37.5 MHz 下限并导致 `SYS1CLK_1US` 定时计算偏差。
5. **PMIC/供电轨现状**：`pm8150_l5`（`vdda-phy`）、`pm8150l_l3`（`vdda-pll`）、`pm8150_l10`（`vcc`）、`pm8150_s4`（`vccq2`）、`pm8150_l9`（`vddp-ref-clk`）是否已由 ABL 上电及实际电压（厂商 DTS 来源 `xiaomi-sm8150-common.dtsi:431-450`）。本仓无写入逻辑，状态 **open-item**。
6. **`CFG1` bit 26（`dev_ref_clk_en_mask` 设备 ref_clk 输出）与设备 `bRefClkFreq` 属性**：`VENDOR_CFG1`（`0xdc`）bit 26 当前值（`ufs-qcom.c:1099-1100`），以及本机 ref_clk 是外部 19.2/38.4 MHz CXO 直连还是需控制器输出；设备当前 `bRefClkFreq` 未读（需 QUERY）。
7. **ABL 交接时的 UFS 链路/设备状态**：link startup 前 `HCS`/`VERSION`/`CAPABILITIES` 初值、是否已处于 active/Hibern8（Linux `ufshcd_link_startup` 的 `link_startup_again` 逻辑 `drivers/ufs/core/ufshcd.c:4974-4979` 正是为此存在，本仓单次 `DME_LINK_STARTUP` 不覆盖 inactive 二次启动场景）；`fDeviceInit` 当前是否已清 0；link startup 后实际工作 mode（预期 PWM-G1，`ufshcd.c:5024-5025`）与 lane 数；直接 READ(10) 不做 `fDeviceInit` 是否稳定成功（真机未验证）。
8. **SMMU SID `0x300` 与 DMA 物理可寻址性**：DTS `iommus = <&apps_smmu 0x300 0>`（`sm8150.dtsi:2080`）；本仓用 `IOMallocContiguous` 物理连续地址直写 `UTRLBA`/`PRDT` 而未配置 SMMU 映射，若 ABL 留下的 SMMU 旁路状态不是 bypass/identity，`dma_pa` 直写可能被 SMMU 拦截（**open-item**，需读 SMMU 或真机读描述符验证；`T-M2-20` 的 `<4G` 检查保证物理地址不截断，但不替代 SMMU 页表配置）。
9. **`bsd_init` UFS 挂载点的 GIC timer / `delay()` 分支状态**：调用 `delay_us` 时 `ml_get_interrupts_enabled()`、`get_preemption_level()` 与 `cpu_idle_latency` 的值（决定 `osfmk/kern/clock.c:1584-1587` 走 `machine_delay_until` 自旋还是 `assert_wait_deadline` 睡眠），以及 GIC timer PPI 是否已能唤醒 `clock_delay_until`（在 UFS 超时前若 `delay()` 睡死会表现为挂载 hang，需与 doorbell timeout 区分）。

---

## 5. 本报告证据采集与临时文件清理说明

- Linux 参考文件通过 `gh api -H "Accept: application/vnd.github.raw" "repos/<repo>/contents/<path>?ref=<pinned_commit>"` 拉取到本卡专属 `tempfile.mkdtemp` 目录（`<linux-tmp>`，模式 `/tmp/t-m1-pre-06-linux-*`），仅做只读文本提取与行号核对；pinned XNU 仅通过 `git --git-dir=<xnu-bare> show <pin>:<path>` 只读读取，未运行 `tools/xnu-tree`。
- 分析完成后已删除 `<linux-tmp>` 临时下载目录与本卡临时辅助文件；证据归档目录中保存了脱敏 `commands.txt`（使用 `<repo>`/`<wt>`/`<linux-tmp>`/`<xnu-cache>` 占位）、关键 DTS/源码行摘录与测试日志（`logs/`）以及清理确认记录。证据目录为本机资料，不进入 git 提交。
