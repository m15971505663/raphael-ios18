# T-M2-PRE-01 — PRE-MORTEM D2 UFS >4 GiB DMA 与 `CAP_64AS` 主机取证与补丁提案

- **任务**：T-M2-PRE-01（只写分析提案与主机模型测试；**不修改任何驱动源码**）
- **Linux pin**：`adc218676eef25575469234709c2d87185ca223a`（v6.12，`pins/linux-reference.toml [mainline]`）
- **XNU pin**：`d4514f0bc1d3f944c22d92e68b646ac3fb40d452`（xnu-11215.81.4，`pins/xnu.toml [xnu].commit`）
- **结论摘要**：`CAP_64AS=0` 时所有 UFS 描述符/基地址字段的安全有效地址上限都是 `0xFFFFFFFF`。本仓当前无条件把整块 `state->dma_pa`（`0x42000` 字节，UTRL/UTMRL/UCD/bounce 全部位于其中）写入 64 位/低与高 32 位地址；代码未读取 `CAP_64AS`，也未检查分配块末字节是否 `< 4 GiB`。pinned Linux 在 `CAP_64AS=0` 时用 32 位 DMA mask 保证所有地址低位，而 pinned XNU `IOMallocContiguous()` 在传入非空 `physicalAddress` 时也通过 `physicalMask = 0xFFFFFFFF ^ (alignment-1)` 把物理页限制在低 32 位（见 §2）；但 UFS 模块自身没有任何显式约定或校验，仍需在后续实施卡补防护。推荐本地实施卡落地“后端 `CAP_64AS` 门控 block 末字节检查 + `dma_free` 释放回调”，XNU glue 用匹配尺寸的 `IOFreeContiguous` 提供释放并加显式 `<4 GiB` 复核。

## 1. 本仓驱动文件清单与精确行号

行号基于本分支 `main` 基线 `66c6df3` 实读复核。

| 文件 | 关键位置 | 事实 |
| --- | --- | --- |
| `drivers/soc/sm8150/ufs/src/sm8150_ufs_backend.c` | `:541-542` | `utrl_pa = dma_pa + 0x0`，`utmrl_pa = dma_pa + 0x400` |
| 同上 | `:554-560` | 无条件写 `UTRLBA`（0x50）低 32 位与 `UTRLBA_H`（0x54）(`utrl_pa >> 32`) |
| 同上 | `:562-568` | 无条件写 `UTMRLBA`（0x70）低 32 位与 `UTMRLBA_H`（0x74）(`utmrl_pa >> 32`) |
| 同上 | `:587-599` | 仅回读 `UTRLBA`/`UTRLBA_H` 并比较低/高 32 位；`UTMRLBA` 无回读 |
| 同上 | `:647-658` | 读 `CAPABILITIES`、`VERSION`，只提取 `nutrs`/`nutmrs`，**未提取/判断 `CAP_64AS`**；`state->capabilities` 保存全值 `:654` |
| 同上 | `:666-675` | 一次 `hw.dma_alloc(..., dma_size=0x42000, &dma_va, &dma_pa)`；只检查非零、对齐、`dma_pa > UINT64_MAX - dma_size` 加法溢出；**未检查 `<4 GiB`，未结合 CAP** |
| 同上 | `:676-683` | 保存 `dma_va/dma_pa`、清零、`dma_flush(dma_pa, size)` |
| 同上 | `:777-870` | 读路径：`ucd_pa=dma_pa+0x1000` (`:783`)、`bounce_pa=dma_pa+0x2000` (`:784`)、`ufs_put_le64(utrd+16, ucd_pa)` (`:828`)、PRDT `ufs_put_le64(prdt+0, bounce_pa)` (`:837`) |
| 同上 | `:873-959` | 写路径：`ucd_pa`/`bounce_pa` (`:884-885`)、UTRD UCD (`:920`)、PRDT (`:926`) |
| 同上 | `:961-1017` | flush 路径：`ucd_pa` (`:969`)、UTRD UCD (`:986`)；无数据 PRDT 不写（`prd_table_length`/offset 为 0，`:989-990`） |
| 同上 | 全文 | 未构造任何 UTMRD 描述符；UTMRL 仅编程基地址寄存器并清零对应内存区域 |
| `drivers/soc/sm8150/ufs/include/sm8150_ufs_backend.h` | `:79-99` | UFSHCI 寄存器偏移（`CAPABILITIES 0x00`、`VERSION 0x08`、`UTRLBA 0x50`、`UTRLBA_H 0x54`、`UTMRLBA 0x70`、`UTMRLBA_H 0x74`） |
| 同上 | `:114-115` | `SM8150_UFS_MASK_TRANSFER_REQ_SLOTS 0x1f`、`SM8150_UFS_MASK_TASK_MGMT_SLOTS 0x7`；无 `CAP_64AS` 宏 |
| 同上 | `:179-203` | 连续 DMA 布局：UTRL `[0x0,0x400)`、UTMRL `[0x400,0x800)`、UCD `0x1000`（cmd 0/resp 512/PRDT 1024，16 B 条目）、bounce `0x2000`、`DMA_SIZE 0x42000`、对齐 `0x400` |
| 同上 | `:265-297` | `struct sm8150_ufs_backend_hw` 回调仅有 `dma_alloc/dma_flush/dma_invalidate`，**没有 `dma_free`** |
| 同上 | `:299-315` | `struct sm8150_ufs_backend_state` 字段（`dma_va/dma_pa/dma_size/capabilities/version/nutrs/nutmrs`） |
| `drivers/soc/sm8150/ufs/src/sm8150_ufs_xnu_glue.c` | `:101-128` | `xnu_dma_alloc` 调 `IOMallocContiguous((uint64_t)size, 0x400, &physical)`；失败/不对齐仅 `return 1`，**未调用 `IOFreeContiguous`**；UFS glue 全文无 `IOFreeContiguous` |
| 同上 | `:130-138` | `xnu_dma_sync`（同时被 `dma_flush`/`dma_invalidate` 使用）调用 `flush_dcache64(pa, (unsigned)size, 1)`，限制 `pa != 0 && size <= 0xffffffff`；传的是物理地址 |
| 同上 | `:205-225` | `raphael_kernel_mount_root` 绑定 `ops.dma_alloc = xnu_dma_alloc` 等 |
| `drivers/soc/sm8150/ufs/src/sm8150_ufs_root.c` | `:154-169`、`:175-190` | `root_mount_internal` 检查并拷贝 `sm8150_ufs_root_ops` 到 `root_state.hw`；同样没有 `dma_free` 字段 |
| `drivers/soc/sm8150/ufs/include/sm8150_ufs_root.h` | `:24-38` | `struct sm8150_ufs_root_ops` 含 `dma_alloc/dma_flush/dma_invalidate`，无 `dma_free` |
| `boards/raphael/board.toml` | `:50-59` | `[memory] physical_ram = "bootloader-reported"`、`xnu_owned_size = "0xbe000000"`（来源 `spec:docs/ARCHITECTURE.md#A.1`，暂定值） |
| 同上 | `:62`、`:125-128` | DTS 兼容注释 `jedec,ufs-2.0`；`dram_base = "0x80000000"` |
| 同上 | `:1441-1481` | `[ufs]` 寄存器/版本来源；`reg_version = "0x08"` (`:1449`)，无 UFSHCI 版本断言 |
| `docs/ARCHITECTURE.md` | `:609-626` | 附录 A.1 `[memory] xnu_owned_size = "0xbe000000"`（片段示例，暂定） |
| `boards/raphael/modules.toml` | `:5-7` | `soc/sm8150/ufs` 同时存在于 `daily`/`debug`/`recovery`（所以本卡只写提案保护 retry-10 单变量基线） |
| `kernel/subsystems/storage/manifest.toml` | `:1-24` | UFS 模块、host tests、limits 与 `next_action` 记录 |
| `drivers/soc/sm8150/ufs/tests/test_ufs_backend.c` | `:25-28`、`:30-78`、`:126-137`、`:346-379`、`:508-515` | `mock_dma_pa=0x10000000`、`struct mock_state`、`mock_dma_alloc`、`setup_mock`（capabilities=(7<<16)|0x1f，bit24=0）、`setup_hw`、UTRL/UTMRL 基地址断言 |
| `drivers/soc/sm8150/ufs/tests/test_ufs_xnu_glue.c` | `:30-34`、`:218-228`、`:383-410` | `mock_dma_pa=0x20000000`、`ops_dma_alloc`、`fill_ops`/`setup_mock`（capabilities=(7<<16)|0x1f） |
| `tests/test_ufs_driver.py` | `:385-419` | `UfsHostTestFailabilityTest` 与 C backend 主机测试基线/变异检查入口 |

其他 DMA 分配点闭包：`drivers/` 下 UFS 模块仅 `sm8150_ufs_xnu_glue.c:114` 一处 `IOMallocContiguous`；`drivers/common/` 无存储相关 DMA 分配。USB 模块另有自己的 `IOMallocContiguous`/`IOFreeContiguous`（`drivers/soc/sm8150/usb/src/sm8150_usb_xnu_glue.c:43-45,170`），不在本卡范围。

## 2. 能力位与 pinned Linux / XNU 取证

### 2.1 pinned Linux（commit `adc218676eef25575469234709c2d87185ca223a`）

- **能力位**：`include/ufs/ufshci.h:77` `MASK_64_ADDRESSING_SUPPORT = 0x01000000`（bit 24）。与 `docs/PRE-MORTEM.md` D2 所写 `CAP bit24` 一致；本仓目前没有这个宏。
- **`CAPABILITIES`/`VERSION` 偏移**：`include/ufs/ufshci.h:25` `REG_CONTROLLER_CAPABILITIES = 0x00`，`:27` `REG_UFS_VERSION = 0x08`；`UTRLBA/UTRLBA_H = 0x50/0x54`（`:42-43`），`UTMRLBA/UTMRLBA_H = 0x70/0x74`（`:47-48`）。
- **`CAP_64AS=0/1` 的 Linux DMA mask**：`drivers/ufs/core/ufshcd.c:10310-10316` `ufshcd_set_dma_mask()`：
  - 有 `MASK_64_ADDRESSING_SUPPORT` 时尝试 `dma_set_mask_and_coherent(dev, DMA_BIT_MASK(64))`；
  - 否则（或 64 位 mask 设置失败）回退 `dma_set_mask_and_coherent(dev, DMA_BIT_MASK(32))`。
  - 在 `ufshcd_init`/probe 顺序里先读 capabilities 再设 mask 再分配 host memory：`ufshcd.c:10411-10424`（`ufshcd_hba_capabilities` → `ufshcd_set_dma_mask` → `ufshcd_memory_alloc`）。
  - `ufshcd.c:2413-2420` 读 `REG_CONTROLLER_CAPABILITIES`；若 quirk `UFSHCD_QUIRK_BROKEN_64BIT_ADDRESS` 则清掉该位（`:2414-2415`），再取 `nutrs/nutmrs`。
  - qcom 变体 `drivers/ufs/host/ufs-qcom.c:837-840` 的 `get_ufs_hci_version()` 返回 `ufshci_version(2, 0)`；`:851-864` 的 `ufs_qcom_advertise_quirks()` 未设置 `UFSHCD_QUIRK_BROKEN_64BIT_ADDRESS`（只对 hw_ver.major==2 设 BROKEN_UFS_HCI_VERSION 等），即 Linux qcom 路径信任控制器上报的 `CAP_64AS` 位。
- **Linux 如何写各地址字段**（注意它不按 CAP 位分支字段宽度，而是靠 DMA mask 保证地址高 32 位为 0）：
  - `ufshcd.c:3877-3930` `ufshcd_memory_alloc`：UCD、UTRDL、UTMRDL 均用 `dmam_alloc_coherent(hba->dev, ...)`，其 `dma_addr_t` 受上面的 DMA mask 约束（CAP=0 时 `<4 GiB`）。
  - `ufshcd.c:3970-4005` `ufshcd_host_memory_configure`：`utrdlp[i].command_desc_base_addr = cpu_to_le64(cmd_desc_element_addr)`（`:3984-3985`），无条件写 64 位字段。
  - `ufshcd.c:2639-2645` `ufshcd_sgl_to_prdt`：`prd->size = cpu_to_le32(len - 1)`、`prd->addr = cpu_to_le64(sg->dma_address)`（`:2643-2645`），PRDT 地址也是 64 位照写。
  - `ufshcd.c:4762-4770` `ufshcd_make_hba_operational`：无条件写 `UTRLBA_L/H` 与 `UTMRLBA_L/H`，高 32 位取 `upper_32_bits(dma_addr)`；`ufshcd.c:10265-10272` 恢复路径相同。
  - 结论：CAP=0 时 Linux 用 DMA mask 保证所有基地址/描述符/PRDT 地址高 32 位为 0；CAP=1 时 `le64` 与 `_H` 都写入完整的 64 位地址。
- **UFSHCI 结构字段与字节偏移**：
  - PRDT 条目 `struct ufshcd_sg_entry`（`include/ufs/ufshci.h:477-482`）：`__le64 addr`（DW0-1，偏移 0，8 字节）、`__le32 reserved`（DW2，偏移 8）、`__le32 size`（DW3，偏移 12；0-based 字节数，最大 256 KiB，`:466-469`）。本仓 `ufs_put_le64(prdt+0, bounce_pa)`、`ufs_put_le32(prdt+8,0)`、`ufs_put_le32(prdt+12, bytes-1)` 与之一一对应。
  - UCD `struct utp_transfer_cmd_desc`（`include/ufs/ufshci.h:494-498`）：`command_upiu[512]`（偏移 0）、`response_upiu[512]`（偏移 512）、`prd_table[]`（偏移 1024）；本仓 UCD/响应/PRDT 偏移一致。
  - UTRD `struct utp_transfer_req_desc`（`include/ufs/ufshci.h:544-558`）：`header` DW0-3 共 16 字节（`:501-533` static_assert），`__le64 command_desc_base_addr` 位于 DW4-5（偏移 16，`:550`），随后 DW6 response length/offset、DW7 PRD length/offset。本仓 `ufs_put_le64(utrd+16, ucd_pa)` 写 DW4/DW5。
  - UTMRD `struct utp_task_req_desc`（`include/ufs/ufshci.h:586-606`）：仅 header + task request/response UPIU，**没有内嵌 DMA 地址字段**；任务管理列表地址只来自 UTMRL 基址寄存器。本仓未实现 UTMRD，`UTMRLBA/_H` 仍无条件写入。
- **UFSHCI 版本**：本仓无显式版本检查，仅 `board.toml:62` 记 DTS `jedec,ufs-2.0`，后端读 `VERSION` (`sm8150_ufs_backend.c:649-655`) 存 `state->version`；qcom 驱动固定报 HCI 2.0（`ufs-qcom.c:837-840`）。`CAP_64AS` bit 24 属于 UFSHCI capabilities 定义，pinned `ufshci.h` 未给出该位引入版本的条件判断。

### 2.2 `_H` 寄存器与 CAP=0 时保留高位的语义（open-item）

- pinned Linux 在 CAP=0 时也写 `UTRLBA_H`/`UTMRLBA_H`（`ufshcd.c:4764-4770`）以及 `utrdlp.command_desc_base_addr` 的 64 位值（`:3984-3985`）和 `prd->addr` 的 64 位值（`:2644`），但此时 DMA mask 为 32 位，因此高 32 位实际为 0。
- pinned `ufshci.h`/`ufshcd.c` 没有说明硬件在 `CAP_64AS=0` 时对**非零**高位写值的行为（忽略高位、保留位报错、或未定义）。这属于 **UFSHCI 规范原文 open-item**，仅靠 pinned Linux 源码不能证明。
- 本仓 `sm8150_ufs_backend.c:591-599` 回读 `UTRLBA_H` 并要求等于 `utrl_pa >> 32`：如果硬件在 CAP=0 时把保留高 32 位读回为 0，本仓当前在 `utrl_pa >= 4 GiB` 时会得到 `ERR_CONTROLLER`（显式失败，但已写坏低 32 位基地址）；如果硬件读回写入值后只取低 32 位寻址，则驱动检查通过但 DMA 落到错误低地址（静默写错内存）。两种行为都不可接受。
- 保守假设：`CAP_64AS=0` 时仅低 32 位有效、高位保留。**只要保证整块 `[dma_pa, dma_pa + dma_size)` 完全位于 `<4 GiB`，所有高 32 位字段自然为 0**，上述两种硬件行为都退化为相同安全结果（写 0 到保留位、回读 0），从而同时规避 open-item 不确定性。这也是推荐方案采用整块 `<4 GiB` 约束的原因。

### 2.3 pinned XNU 分配 API（commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`）

- `IOMallocContiguous(size, alignment, &physical)` 声明：`iokit/IOKit/IOLib.h:243-252`（`physicalAddress` 参数被标为 deprecated，推荐改用 `IODMACommand`/`IOBufferMemoryDescriptor`）。实现：`iokit/Kernel/IOLib.cpp:851-901`。
- **关键取证**：当 `physicalAddress != NULL` 时，`iokit/Kernel/IOLib.cpp:873-877` 计算
  `alignMask = alignment - 1; physicalMask = (0xFFFFFFFF ^ alignMask);`
  然后调用 `IOBufferMemoryDescriptor::inTaskWithPhysicalMask(kernel_task, kIOMemoryPhysicallyContiguous, size, physicalMask)`。
  - `IOBufferMemoryDescriptor::inTaskWithPhysicalMask` 声明/文档：`iokit/IOKit/IOBufferMemoryDescriptor.h:261-268`（文档明确举例 `0x00000000FFFFFFFFULL` 表示 32 位硬件地址）；实现转发 `initWithPhysicalMask(..., alignment=1, physicalMask)`：`iokit/Kernel/IOBufferMemoryDescriptor.cpp:532-545`。
  - `initWithPhysicalMask` 在 `alignment <= 1` 时由 `physicalMask` 推导 `highestMask = physicalMask | alignment` 并把对齐提升到页大小：`IOBufferMemoryDescriptor.cpp:241-247`。
  - 无 system IOMapper 时走 `IOKernelAllocateWithPhysicalRestrict(..., highestMask, alignment, contig)`：`IOBufferMemoryDescriptor.cpp:304-329`；该函数在 `iokit/Kernel/IOLib.cpp:722-783` 把 `maxPhys`/`atop(maxPhys)` 传给 `kmem_alloc_contig`（`:777-780`），非连续路径低内存用 `KMA_LOMEM`（`:770-772`）。
  - 有 system IOMapper 时把 `mapSpec.numAddressBits` 设为 32 并把 `highestMask` 清零（`IOBufferMemoryDescriptor.cpp:274-284`），此时物理上限由 mapper 处理，而 `xnu_dma_alloc` 直接取 `bmd->getPhysicalAddress()` 的语义在该路径下需真机/源码进一步核实（当前 SM8150 无 SMMU/IOMMU 驱动，`IOMapper::gSystem` 预期为空，但本卡不把它当作已证事实）。
- 因此 pinned XNU 的 `IOMallocContiguous(size, 0x400, &physical)` 在无 system mapper 路径下把 `physicalMask` 限制为 `0xFFFFFC00`（等价低 32 位内 + 1 KiB 对齐），实际给出的物理地址应 `<4 GiB`。但：
  - UFS 模块没有把这一点写成 `hw->dma_alloc` 契约，也没有显式复核返回值；
  - `xnu_dma_alloc` (`sm8150_ufs_xnu_glue.c:101-128`) 在不对齐/失败时未释放已分配内存（现有代码无 `IOFreeContiguous`）；UFS backend 也没有 `dma_free` 回调，后分配阶段的任何失败（`:671-675` 检查、`:680-683` flush、`:685-696` HCE/UIC/make_operational）均不会释放。
- pinned XNU 另有 `IOFreeContiguous(address, size)`：声明 `iokit/IOKit/IOLib.h:254-260`，实现 `iokit/Kernel/IOLib.cpp:903-935`；`size` 必须与分配时一致（实现里 `assert(size)`，`:915`）。注意 UFS glue 当前**完全没有**释放代码；实现时必须传与 `IOMallocContiguous` 相同的 `size`（`SM8150_UFS_DMA_SIZE` / `xnu_dma_alloc` 的 `size` 参数）。
- 关于 `withPhysicalMask`：pinned 树中实际存在的类方法是 `IOBufferMemoryDescriptor::initWithPhysicalMask` / `inTaskWithPhysicalMask`（`IOBufferMemoryDescriptor.h:99-104,264-268`，实现 `IOBufferMemoryDescriptor.cpp:179-329,532-545`）；全树 `git grep withPhysicalMask` 未见 `IOMemoryDescriptor::withPhysicalMask` 独立符号。`IODMACommand` 存在于 `iokit/IOKit/IODMACommand.h:53-64`，但需要配合 IOMemoryDescriptor 使用且为 C++ 类；当前 UFS glue 是 C 文件，直接改用 BMD C++ API 面更大，且 `IOMallocContiguous` 已通过上述路径实现了 32 位 physical mask。最小 XNU 侧改动应为保留 `IOMallocContiguous`（并在注释/静态测试中引用本证据）、提供 `dma_free` 调用 `IOFreeContiguous`、再在 `xnu_dma_alloc` 内显式复核 `<4 GiB` 作为不依赖 deprecated API 隐式行为的保险。

## 3. DMA 地址字段完整盘点表

判定分类：**确定 `<4G` 限制**（CAP=0 时字段高位保留/仅低 32 位有效，保守假设必须地址完全 `<4 GiB`）；**确定 64 位可用**（CAP=1）；**open-item**（硬件对 CAP=0 非零高位的具体反应未由 pinned 源码证明，按保守 `<4G` 处理）。

| # | 逻辑地址值 | 本仓代码位置 | 写入宽度/函数 | `include/ufs/ufshci.h` 字段与字节偏移 | CAP_64AS=0 判定 | CAP_64AS=1 判定 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | UTRL 基地址 `utrl_pa = dma_pa + 0x0` 低 32 位 | `sm8150_ufs_backend.c:541,554-556` | `ufs_ctrl_write(REG_UTRLBA=0x50, (uint32_t)(utrl_pa & 0xffffffff))` | 寄存器 `REG_UTP_TRANSFER_REQ_LIST_BASE_L = 0x50`（`ufshci.h:42`） | 确定 `<4G` 限制（低 32 位） | 低 32 位合法（64 位由 #2 补充） |
| 2 | UTRL 基地址高 32 位 | `sm8150_ufs_backend.c:541,557-560` | `ufs_ctrl_write(REG_UTRLBA_H=0x54, (uint32_t)(utrl_pa >> 32))` | 寄存器 `REG_UTP_TRANSFER_REQ_LIST_BASE_H = 0x54`（`ufshci.h:43`） | 确定 `<4G` 限制；高位非零为保留位写入（open-item 具体硬件行为，保守必须为 0） | 64 位高位合法 |
| 3 | UTMRL 基地址 `utmrl_pa = dma_pa + 0x400` 低 32 位 | `sm8150_ufs_backend.c:542,562-564` | `ufs_ctrl_write(REG_UTMRLBA=0x70, (uint32_t)(utmrl_pa & 0xffffffff))` | 寄存器 `REG_UTP_TASK_REQ_LIST_BASE_L = 0x70`（`ufshci.h:47`） | 确定 `<4G` 限制 | 低 32 位合法 |
| 4 | UTMRL 基地址高 32 位 | `sm8150_ufs_backend.c:542,565-568` | `ufs_ctrl_write(REG_UTMRLBA_H=0x74, (uint32_t)(utmrl_pa >> 32))` | 寄存器 `REG_UTP_TASK_REQ_LIST_BASE_H = 0x74`（`ufshci.h:48`） | 确定 `<4G` 限制 / open-item（高位必须 0） | 64 位高位合法；本仓未构造 UTMRD，仅编程基址 |
| 5 | UTRD `command_desc_base_addr` = `ucd_pa = dma_pa + 0x1000`（读路径） | `sm8150_ufs_backend.c:783,828` | `ufs_put_le64(utrd+16, ucd_pa)`（写 DW4 低 32 + DW5 高 32） | `struct utp_transfer_req_desc.command_desc_base_addr` DW4-5，UTRD 偏移 16，`__le64`（`ufshci.h:544-558`，字段 `:550`） | 确定 `<4G` 限制（DW5 高 32 位保留/忽略；保守必须 0） | 64 位合法 |
| 6 | UTRD `command_desc_base_addr` = `ucd_pa`（写路径） | `sm8150_ufs_backend.c:884,920` | `ufs_put_le64(utrd+16, ucd_pa)` | 同上 `ufshci.h:550` | 确认 `<4G` 限制 | 64 位合法 |
| 7 | UTRD `command_desc_base_addr` = `ucd_pa`（flush 路径，无数据） | `sm8150_ufs_backend.c:969,986` | `ufs_put_le64(utrd+16, ucd_pa)` | 同上 `ufshci.h:550`；PRDT length/offset 为 0（`backend.c:989-990`） | 确认 `<4G` 限制 | 64 位合法 |
| 8 | PRDT 数据缓冲地址 `bounce_pa = dma_pa + 0x2000`（读路径） | `sm8150_ufs_backend.c:784,837` | `ufs_put_le64(prdt+0, bounce_pa)`（PRDT 位于 `ucd+1024`，UTRD prd_table_offset=256 DW，`:833-834`） | `struct ufshcd_sg_entry.addr` DW0-1，PRDT 条目偏移 0，`__le64`（`ufshci.h:477-482`） | 确定 `<4G` 限制（高 32 位保留/忽略；保守必须 0） | 64 位合法 |
| 9 | PRDT 数据缓冲地址 `bounce_pa`（写路径） | `sm8150_ufs_backend.c:885,926` | `ufs_put_le64(prdt+0, bounce_pa)`（`:927` reserved=0，`:928` size=bytes-1） | 同上 `ufshci.h:478`；reserved DW2 `:479`，size DW3 `:480` | 确认 `<4G` 限制 | 64 位合法 |
| 10 | UTMRD 请求/响应内嵌地址字段 | 未实现；仅 `UTMRLBA/_H`（`backend.c:562-567`） | 无 | `struct utp_task_req_desc`（`ufshci.h:586-606`）无地址字段 | 不适用（未实现）；若未来实现任务管理，UTMRL 基址受 #3/#4 相同的 `<4G` 限制 | 不适用/64 位基址合法 |
| 11 | PRDT size 字段/UTRD 长度偏移 | `backend.c:839,928,830-834,921-925,989-990` | `ufs_put_le32`、`ufs_put_le16` | `ufshcd_sg_entry.size` DW3 `ufshci.h:480`，UTRD DW6/DW7 字段 `ufshci.h:551-558` | 非地址字段；但若块跨 4G，PRDT base 截断仍会导致数据缓冲区错误 | 非地址字段 |

补充：`sm8150_ufs_backend.c:842-849/931-938/951-956/993-997/1010-1015` 的 `dma_flush`/`dma_invalidate` 使用 `state->dma_pa` 与 `bounce_pa` 做 cache 维护，不是写入控制器的描述符字段，但这些调用传入的是**物理地址**（`sm8150_ufs_xnu_glue.c:130-138` 调 `flush_dcache64(pa, size, 1)`），若 `dma_pa` 高则同样受高位语义影响；整块约束一并覆盖它。

## 4. 触发条件与影响证明

### 4.1 区间谓词（精确闭区间，无 off-by-one）

设整块 DMA 分配为 `[dma_pa, dma_pa + dma_size)`，首字节 `dma_pa`，末字节 `dma_pa + dma_size - 1`；本仓 `dma_size = SM8150_UFS_DMA_SIZE = 0x42000`（`sm8150_ufs_backend.h:193`），字段偏移 `0x0/0x400/0x1000/0x2000`。

- **先决溢出条件**：`dma_pa + dma_size > UINT64_MAX`（等价现有前置检查 `dma_pa > UINT64_MAX - dma_size`，`backend.c:673`）。必须用 Python 精确大整数或先检查 `dma_pa > UINT64_MAX - dma_size`，不能让 C 的 `uint64_t` 加法回绕；否则接近 `UINT64_MAX` 的地址会被回绕成低地址误判安全。
- **跨 4 GiB 边界**：`dma_pa <= 0xFFFFFFFF` 且 `dma_pa + dma_size - 1 >= 0x100000000`。
- **整块高于 4 GiB**：`dma_pa >= 0x100000000`。
- **安全闭区端点**：`dma_pa + dma_size - 1 == 0xFFFFFFFF` 时安全（末字节正好在 4 GiB 下最后一个字节；例如 `dma_pa = 0x100000000 - 0x42000 = 0xFFFBE000`，字段最高是 `bounce_pa=0xFFFC0000`）。
- **第一个不安全端点**：`dma_pa + dma_size - 1 == 0x100000000`（`dma_pa = 0x100000000 - 0x42000 + 1 = 0xFFFBE001`）时末字节已到 4 GiB；此时 `ucd_pa=0xFFFBF001`、`bounce_pa=0xFFFC0001` 描述符基址仍 `<4G`，**只有整块末字节检查能抓到**，单看字段地址会漏判。
- 若 `dma_pa = 0x100000000`（整块起点正好 4 GiB）：低 32 位别名为 UTRL `0x0`、UTMRL `0x400`、UCD `0x1000`、bounce `0x2000`；若硬件按低 32 位寻址（或忽略高字），控制器会读写低 4 GiB 的 0/0x400/0x1000/0x2000 物理内存（通常正好是内核/低端内存），不是简单 IO 错误，而是**静默写错内核内存或把错误页面当数据读入文件系统缓冲**。
- 中段跨边界示例 `dma_pa=0xFFFFF000`：UTRL `0xFFFFF000`/UTMRL `0xFFFFF400` 合法，UCD `0x100000000` 截断为低 32 位 `0x0`，bounce `0x100001000` 截断为 `0x1000`（PRDT 指向 bounce 低地址别名，DMA 读/写错 4 KiB 附近内存，且 OCS 仍可能报告成功，属于静默数据损坏）。

### 4.2 物理 RAM 窗口交叠

- `boards/raphael/board.toml:50-59`：`physical_ram = "bootloader-reported"`，`xnu_owned_size = "0xbe000000"`（来源 `spec:docs/ARCHITECTURE.md#A.1`，是**暂定值而非已证真机 `memSize`**）；`dram_base = "0x80000000"`（`:125-128`）。`docs/ARCHITECTURE.md:609-626` 的 A.1 也是 `xnu_owned_size = "0xbe000000"` 片段。
- 以暂定窗口计算：`[0x80000000, 0x80000000 + 0xbe000000) = [0x80000000, 0x13e000000)`，末字节 `0x13dffffff`。与 `[0x100000000, +inf)` 交叠字节数 `= 0x13e000000 - 0x100000000 = 0x3e000000`（992 MiB）。即若真机 `memSize` 接近暂定值，存在 >4 GiB 物理 RAM，IOMalloc 若不受 mask 约束可能返回 ≥4 GiB 页。
- 对任意真实 `real_phys_size`（base 记 `B=0x80000000`）：`bytes_above_4g = max(0, B + real_phys_size - max(B, 0x100000000))`；因 `B < 4G`，当 `real_phys_size <= 0x80000000` 时为 0，否则为 `real_phys_size - 0x80000000`。结论不依赖暂定值本身。

### 4.3 两个独立子问题与后果

- **(A) `CAP_64AS=1`**：本仓把 UCD/PRDT 地址通过 `ufs_put_le64` 写入 `__le64` 字段（DW4/DW5、PRDT DW0-1），并写 `UTRLBA_H/UTMRLBA_H`；pinned `ufshci.h` 的 PRDT/UTRD 地址字段本身就是 64 位（`ufshci.h:477-482,544-558`），pinned Linux 在 64 位 mask 下也就是这样无条件写 64 位值（`ufshcd.c:3984-3985,2643-2645,4762-4770`）。因此在 `CAP_64AS=1` 且已有 `UINT64_MAX` 溢出前置检查下，本仓 64 位字段写入本身正确、没有其他 32 位限制（PRDT size 仍是 32 位字节数上限 256 KiB，见 `ufshci.h:466-469`、本仓 `PRDT_MAX_BYTES=0x40000`，不是地址位宽问题）。前提是控制器真实上报 `CAP_64AS=1` 且 64 位地址路径可用（真机未测，见 open items）。
- **(A2) `CAP_64AS=0`**：所有字段的有效地址被限制在 32 位；高位为非零属于保留/忽略或未定义。本仓未检查 CAP、未限制分配，高地址字段会被保留高字忽略（或触发回读失败/控制器异常）。`backend.c:591-599` 的 UTRL 回读在硬件忽略保留高位时会失败返回 `ERR_CONTROLLER`，但硬件若只取低 32 位寻址则会把 DMA 落到别名地址。
- **(B) 后果**：UCD 或 PRDT/bounce 高 32 位被截断/忽略 → 控制器按低 32 位物理地址读写：
  - 读：控制器从错误物理页把数据写入 bounce，再复制给 HFS+/上层 → 把内核内存内容当磁盘数据解析，可能触发错误 HFS 结构/崩溃/信息泄露；
  - 写：控制器把设备数据写到低 4 GiB 别名物理页（可能是内核代码/数据、页表、DMA 结构自身）→ 静默内核内存破坏；同时原目标缓冲区未更新，文件系统元数据可能不一致；
  - 这类错误通常不会由 OCS 报告（控制器认为命令成功），只有回读 `UTRLBA_H` 失败或后续访问异常才可能暴露，因此属于“静默写错内存”风险而非普通 IO 报错。必须先于任何 UFS 根卷挂载验证消除。

## 5. 最小修复提案对比与推荐

### 5.1 方案对比

**方案 1（后端 `CAP_64AS` 门控 + 失败释放回调）**：在 `sm8150_ufs_backend_init` 已经读到 `state->capabilities` 之后、分配并校验 `dma_pa` 之后、`dma_flush`/寄存器编程之前，增加：
`若 !(capabilities & SM8150_UFS_CAP_64_ADDRESSING) 且 dma_pa + dma_size - 1 > UINT32_MAX，则释放 DMA 内存并返回 SM8150_UFS_BACKEND_ERR_DMA`。
- 优点：不依赖分配器/IOMMU 行为；直接以 UFSHCI 能力位为准，覆盖“整块跨 4G”与“整块高于 4G”两种情形；主机测试可注入 fake `dma_pa` 精确覆盖边界并验证错误码与释放次数；对 `CAP_64AS=1` 仍允许未来 64 位分配。
- 局限：现有 `sm8150_ufs_backend_hw`/`sm8150_ufs_root_ops` 没有 `dma_free` 回调，释放需新增少量接口与测试桩同步（只影响 UFS 模块，不改 XNU 语义）；若真实设备 `CAP_64AS=0` 而分配器总给高地址，则 probe 失败而非自动降级到低地址（pinned XNU 现有 `IOMallocContiguous` 已给低地址，所以实际不太会发生；如将来发生需在分配契约层再改）。

**方案 2（在 `xnu_dma_alloc` 把物理上限显式约束 `<4G`）**：
- 取证发现 pinned XNU `IOMallocContiguous(..., &physical)` 通过 `physicalMask=(0xFFFFFFFF ^ (alignment-1))` 走 `IOBufferMemoryDescriptor::inTaskWithPhysicalMask` / `IOKernelAllocateWithPhysicalRestrict`，本质上已把物理页限制在低 32 位（见 §2.3）。若要显式实现/加固，可在 `sm8150_ufs_xnu_glue.c` 的 `xnu_dma_alloc` 增加对返回 `physical` 的 `<4 GiB` 复核，拒绝时调用 `IOFreeContiguous(address, (uint64_t)size)` 释放（大小必须与 `IOMallocContiguous` 的 `size` 完全一致）；若未来直接改用 BMD API，可用 `IOBufferMemoryDescriptor::inTaskWithPhysicalMask(kernel_task, kIOMemoryPhysicallyContiguous, size, 0x00000000FFFFFFFFULL)`（该 C++ API 存在于 pinned 头文件，但当前 C 文件 glue 直接调用需 C++ 桥接，改动面更大，不建议本步引入）。
- 优点：不改 backend/hw/root 头文件 ABI，不新增回调，C 改动极小，统一对 `CAP_64AS=0/1` 都保守 `<4G`；当前 pinned XNU 已在此路径满足约束，因此既简单又保守合规。
- 局限：只保护生产 XNU glue，`hw->dma_alloc` 注入 fake（主机测试）仍可能返回 ≥4G，后端契约仍无自我保护；且依赖 `IOMallocContiguous` 的 deprecated 行为（若 future 改用其它分配器、或出现 system IOMapper 路径，可能不再由该 mask 保证）。对性能/可分配性：`0x42000`（264 KiB）在 raphael 2 GiB 低 4G 窗口（`0x80000000` 起至少 2 GiB）中分配压力极小；统一 `<4G` 会损失 >4G 内存用于该单块 DMA 的机会，但对启动一次性 264 KiB 缓冲区可忽略，且可保证 `CAP=0` 安全、避免 CAP 门控写入复杂度。

**方案 3（同时做 CAP_64AS 门控 64 位描述符字段写入 + `<4G`/CAP 分配约束）**：
- 即仅在 `CAP_64AS=1` 时写 UTRD/PRDT 高 32 位，CAP=0 时强制写 0；再加分配约束。分析：CAP=1 时本仓现有 `ufs_put_le64` 与 `_H` 写入已与 pinned Linux 一致（Linux 也无条件写 64 位字段），CAP=0 时若整块 `<4G` 高 32 位自然为 0；因此**额外按 CAP 门控字段写入属于过度设计**，只会增加分支/测试面，不解决 CAP=0 时分配在高地址的问题；只有当决定支持 CAP=1 分配 `≥4 GiB` 且要兼容 CAP=0 同一份代码路径时，才需要把字段宽度门控与分配 mask 联动。

**单一推荐**：采用**方案 1 作为后端主防护**（以硬件 `CAP_64AS` 为准检查整块末字节；失败返回 `SM8150_UFS_BACKEND_ERR_DMA` 并释放），同时按方案 2 在 XNU glue 补 `xnu_dma_free`（`IOFreeContiguous` 大小与 alloc 一致）和一次显式 `<4 GiB` 复核（防御 deprecated API 行为变化/IOMMU 路径，统一保守限制）；不实施方案 3 的 64 位字段条件写入。

### 5.2 精确 diff 提案文本（仅提案，**本卡未改动这些文件**）

以下 diff 的上下文行均按当前分支文件内容核对；实施卡落地时需同时更新 UFS 主机测试桩（见 §5.3）。

#### (1) `drivers/soc/sm8150/ufs/include/sm8150_ufs_backend.h`

```diff
--- a/drivers/soc/sm8150/ufs/include/sm8150_ufs_backend.h
+++ b/drivers/soc/sm8150/ufs/include/sm8150_ufs_backend.h
@@
 #define SM8150_UFS_MASK_TRANSFER_REQ_SLOTS 0x1fu
 #define SM8150_UFS_MASK_TASK_MGMT_SLOTS 0x7u
+/* include/ufs/ufshci.h:77 MASK_64_ADDRESSING_SUPPORT (bit 24). */
+#define SM8150_UFS_CAP_64_ADDRESSING 0x01000000u
 #define SM8150_UFS_MAX_TRANSFER_REQ_SLOTS 32u
@@
     int (*dma_alloc)(void *ctx, size_t size, void **va, uint64_t *pa);
+    void (*dma_free)(void *ctx, void *va, size_t size);
     int (*dma_flush)(void *ctx, uint64_t pa, size_t size);
```

#### (2) `drivers/soc/sm8150/ufs/src/sm8150_ufs_backend.c`

```diff
--- a/drivers/soc/sm8150/ufs/src/sm8150_ufs_backend.c
+++ b/drivers/soc/sm8150/ufs/src/sm8150_ufs_backend.c
@@
     if (hw == NULL ||
         hw->controller_size < SM8150_UFS_CONTROLLER_SIZE ||
         hw->phy_size < SM8150_UFS_PHY_SIZE || hw->delay_us == NULL ||
-        hw->reset_core == NULL || hw->dma_alloc == NULL ||
+        hw->reset_core == NULL || hw->dma_alloc == NULL ||
+        hw->dma_free == NULL ||
         hw->dma_flush == NULL || hw->dma_invalidate == NULL ||
@@
     if (((uintptr_t)dma_va & (SM8150_UFS_UTRL_ALIGN - 1u)) != 0u ||
         (dma_pa & (SM8150_UFS_UTRL_ALIGN - 1u)) != 0u ||
         dma_pa > UINT64_MAX - (uint64_t)state->dma_size) {
+        state->hw.dma_free(state->hw.ctx, dma_va, state->dma_size);
         return SM8150_UFS_BACKEND_ERR_DMA;
     }
+    /* CAP_64AS=0: entire block (all descriptor/base/bounce fields) must end
+     * below 4 GiB; overflow was rejected above (backend.c:673). */
+    if ((state->capabilities & SM8150_UFS_CAP_64_ADDRESSING) == 0u &&
+        dma_pa + (uint64_t)state->dma_size - 1u > UINT32_MAX) {
+        state->hw.dma_free(state->hw.ctx, dma_va, state->dma_size);
+        return SM8150_UFS_BACKEND_ERR_DMA;
+    }
     state->dma_va = dma_va;
```

注意：条件 `dma_alloc(...) != 0 || dma_va == NULL || dma_pa == 0u`（`:666-669`）失败时没有有效分配，不调用 free；其余 `dma_pa` 校验失败与 CAP 检查失败均调用 `dma_free`。`CAP_64AS=1` 时本检查不触发（高地址放行，字节宽度由 `le64`/`_H` 写入保证）；`UINT64_MAX` 回绕仍由原有 `:673` 前置检查拒绝。

#### (3) `drivers/soc/sm8150/ufs/include/sm8150_ufs_root.h`

```diff
--- a/drivers/soc/sm8150/ufs/include/sm8150_ufs_root.h
+++ b/drivers/soc/sm8150/ufs/include/sm8150_ufs_root.h
@@
     int (*reset_core)(void *ctx, bool assert_reset);
     int (*dma_alloc)(void *ctx, size_t size, void **va, uint64_t *pa);
+    void (*dma_free)(void *ctx, void *va, size_t size);
     int (*dma_flush)(void *ctx, uint64_t pa, size_t size);
```

#### (4) `drivers/soc/sm8150/ufs/src/sm8150_ufs_root.c`

```diff
--- a/drivers/soc/sm8150/ufs/src/sm8150_ufs_root.c
+++ b/drivers/soc/sm8150/ufs/src/sm8150_ufs_root.c
@@
     if (ops == NULL || ops->map_mmio == NULL || ops->delay_us == NULL ||
         ops->reset_core == NULL || ops->dma_alloc == NULL ||
+        ops->dma_free == NULL ||
         ops->dma_flush == NULL || ops->dma_invalidate == NULL ||
@@
     root_state.hw.power_on = NULL;
     root_state.hw.dma_alloc = ops->dma_alloc;
+    root_state.hw.dma_free = ops->dma_free;
     root_state.hw.dma_flush = ops->dma_flush;
```

#### (5) `drivers/soc/sm8150/ufs/src/sm8150_ufs_xnu_glue.c`

```diff
--- a/drivers/soc/sm8150/ufs/src/sm8150_ufs_xnu_glue.c
+++ b/drivers/soc/sm8150/ufs/src/sm8150_ufs_xnu_glue.c
@@
 extern void *IOMallocContiguous(uint64_t size, uint64_t alignment,
                                 uint64_t *physical_address);
+extern void IOFreeContiguous(void *address, uint64_t size);
 extern void flush_dcache64(uint64_t addr, unsigned count, int phys);
@@
     address = IOMallocContiguous((uint64_t)size, SM8150_UFS_UTRL_ALIGN,
                                  &physical);
     if (address == NULL || physical == 0u ||
         ((uintptr_t)address & (SM8150_UFS_UTRL_ALIGN - 1u)) != 0u ||
         (physical & (SM8150_UFS_UTRL_ALIGN - 1u)) != 0u) {
+        if (address != NULL) {
+            IOFreeContiguous(address, (uint64_t)size);
+        }
+        return 1;
+    }
+    /* IOMallocContiguous(&physical) uses physicalMask 0xFFFFFFFF ^ alignMask
+     * (pinned XNU iokit/Kernel/IOLib.cpp:873-877); keep an explicit 32-bit
+     * bound check so the UFS contract does not silently depend on it. */
+    if (physical > 0xffffffffu ||
+        (uint64_t)size - 1u > 0xffffffffu - physical) {
+        IOFreeContiguous(address, (uint64_t)size);
         return 1;
     }
     bytes = (uint8_t *)address;
@@
     *va = address;
     *pa = physical;
     return 0;
 }
 
+static void xnu_dma_free(void *ctx, void *va, size_t size)
+{
+    (void)ctx;
+    if (va == NULL || size == 0u) {
+        return;
+    }
+    IOFreeContiguous(va, (uint64_t)size);
+}
+
 static int xnu_dma_sync(void *ctx, uint64_t pa, size_t size)
@@
     ops.reset_core = xnu_reset_core;
     ops.dma_alloc = xnu_dma_alloc;
+    ops.dma_free = xnu_dma_free;
     ops.dma_flush = xnu_dma_sync;
```

释放路径核对：`xnu_dma_alloc` 分配调用的 `size` 参数就是 `SM8150_UFS_DMA_SIZE`（由 backend `:666` 传入，root 透传），释放处 `IOFreeContiguous(address, (uint64_t)size)` 使用同一个 `size`，与 pinned `IOFreeContiguous` 声明 `vm_size_t size`（`IOKit/IOLib.h:260`）及实现 `assert(size)`（`IOLib.cpp:915`）一致；现有 UFS 代码没有任何释放点，USB glue 的现成模式为 `extern void IOFreeContiguous(void *address, uint64_t size);`（`drivers/soc/sm8150/usb/src/sm8150_usb_xnu_glue.c:43-45`）。若 `IOMallocContiguous` 返回 `address != NULL` 但不对齐/超 32 位，新增分支会先 `IOFreeContiguous` 再返回失败，不再泄漏。

### 5.3 现有 UFS 主机测试与后续实施卡应新增的用例清单

现有主机测试文件/注入点（本卡未修改）：
- C backend：`drivers/soc/sm8150/ufs/tests/test_ufs_backend.c`——`struct mock_state`（`:30-78`）、`mock_dma_pa = 0x10000000`（`:28`）、`mock_dma_alloc`（`:126-137`）、`setup_mock`（`:346-366`，capabilities 默认 `(7u<<16)|0x1fu` 不含 bit24）、`setup_hw`（`:368-380`）、`mock_dma_flush`（`:139-150`）、init 失败断言（`:579-610`）。
- C root/glue 主机测试：`drivers/soc/sm8150/ufs/tests/test_ufs_xnu_glue.c`——`ops_dma_alloc`（`:218-228`）、`fill_ops`（`:396-410`）、`setup_mock` capabilities（`:383-394`）；实际 `xnu_dma_alloc/xnu_dma_free` 由 `tests/test_storage_glue.py` 做源码静态校验（`:160-207` 检查符号引用、`:247+` 检查 manifest/wiring）。
- Python 驱动/变异测试：`tests/test_ufs_driver.py`——`UfsHostTestFailabilityTest`（`:385+`）。

后续实施卡应新增测试设计：
1. 将 `mock_dma_pa` 从 `static const` 改为 `struct mock_state` 字段（默认 `0x10000000`），新增 `int dma_free_calls`、`size_t dma_free_size`、`mock_dma_free`（记录并清空 `*va`/不释放静态数组），并加入 `setup_hw`。
2. `CAP_64AS=0` + `mock_dma_pa = 0x100000000`：`sm8150_ufs_backend_init` 返回 `SM8150_UFS_BACKEND_ERR_DMA`，`state.initialized == 0`，`dma_free_calls == 1`，`dma_free_size == SM8150_UFS_DMA_SIZE`，且未写 UTRL/UTMRL 寄存器（或写后立即失败前的控制器写计数为 0——按实际实现验证在 0x42000 分配后检查位于寄存器编程前）。
3. `CAP_64AS=0` + `mock_dma_pa = 0x100000000 - SM8150_UFS_DMA_SIZE + 1`（末字节 `0x100000000`，首字节 `<4G`）：返回 `ERR_DMA`，释放 1 次。
4. `CAP_64AS=0` + `mock_dma_pa = 0x100000000 - SM8150_UFS_DMA_SIZE`（末字节 `0xFFFFFFFF` 恰好安全）：init `OK`，`dma_free_calls == 0`，UTRLBA_H/UTMRLBA_H 为 0。
5. `CAP_64AS=0` + `mock_dma_pa = 0xFFFFF000`（UCD/bounce 跨 4G）：返回 `ERR_DMA`；再测 `mock_dma_pa = 0x100000000 - SM8150_UFS_DMA_SIZE + 2` 末字节 `0x100000001` 也拒绝。
6. `CAP_64AS=0` + `mock_dma_pa = UINT64_MAX - SM8150_UFS_DMA_SIZE + 1`（`uint64` 加法溢出）：由既有 `:673` 检查返回 `ERR_DMA`，`dma_free_calls == 1`（确认修改后的释放路径覆盖溢出分支），不得回绕为低地址通过。
7. `CAP_64AS=1`（`mock_controller[CAPABILITIES/4] = (7u<<16)|0x1fu|0x01000000u`）+ `mock_dma_pa = 0x100000000`：按推荐后端策略放行 init `OK`，UTRLBA_H=1、UTMRLBA_H=1，PRDT/UTRD 高字正确，`dma_free_calls == 0`；并在 `test_ufs_xnu_glue.c` 的 `fill_ops` 增加 `ops_dma_free = ops_dma_free`（记录释放）避免 `ops->dma_free == NULL` 触发 `INVALID_ARGUMENT`。
8. `tests/test_ufs_driver.py` 增加 failability 变异：去掉 backend CAP 检查或把 `>` 改成 `>=`/仅检查 `dma_pa <= 0xFFFFFFFF` 时，C backend 主机测试应失败；`tests/test_storage_glue.py` 在源码引用清单中加入 `IOFreeContiguous`（`iokit/IOKit/IOLib.h:254-260`、`iokit/Kernel/IOLib.cpp:903-935`）并在 `README.md`/header 注释补 `dma_free` 说明。
9. 注意现有 `sm8150_ufs_backend_deinit`（`backend.c:701-706`）仍只清零 state、不释放 DMA；本次最小提案不改变既有生命周期语义，若后续要求正常关机/deinit 释放，应单独立项并配套 `dma_free`（现有 `xnu_dma_alloc` 失败路径也无清理，实施卡一并按第 5 条 diff 处理）。

### 5.4 与 `T-M1-16` retry-10 的关系和先后顺序建议

- 本卡零驱动改动、零真机操作，不改变 `T-M1-16` retry-10 的单变量 RAM-only 基线；retry-10 期间不应混入本次 UFS 补丁，以免混淆启动路径变量。
- 若 retry-10 完成后主控计划在真机进入 UFS 根卷挂载（`kernel/patches/xnu-11215.81.4/core/0003`/`0005` 的 `vfs_mountroot`/HFS rw），建议主控**先立实施卡落地本提案的后端 `<4 GiB`/`CAP_64AS` 防护及 `dma_free`/主机测试，再开启真机 UFS+HFS 根挂载验证**；理由是 `CAP_64AS` 实际值尚未在真机读取，且当前 UFS 驱动自身不拒绝高地址分配，而 pinned XNU `IOMallocContiguous` 的 32 位 mask 行为在 SMMU/IOMMU 未接入前依赖当前实现细节，先补齐显式防护可避免“静默写错内核内存”的高风险失败干扰 M1 根挂载定位。

## 6. 主机模型测试与验证结果

- 新增 `tests/test_ufs_dma_boundary_model.py`（纯标准库 `unittest`，不读网络/仓库外文件/不依赖下载源码；常量来源逐行注释；首部 docstring 说明能抓的缺陷）。
- 双实现互验：
  - `evaluate_fields_closed_form()`：O(1) 区间/偏移公式，前置 `dma_pa + dma_size > UINT64_MAX` 溢出判定；
  - `evaluate_fields_reference()`：按 4 KiB 页步进枚举 block 覆盖页，逐字段拆分低/高 32 位写入词，检查 `CAP_64AS=0` 每字段最大可表示地址 `0xffffffff`，返回违规集合与截断后有效地址。
- 参数网格：`dma_size ∈ {0x42000, 0x42001, 0x44000, 0x80000, 0x100000}` × 每个 size 的 17 个 `dma_pa`（含 `0`、`0x1000`、`0x80000000`、`0x13dffffff`、`0xffffffff - size ±` 邻域、`0x100000000 - 0x400`、`0x100000000` 邻域、`UINT64_MAX - size ±` 邻域、`UINT64_MAX`）× `cap_64as ∈ {0,1}`，共 170 组逐项断言两套实现报告完全相等（`status/block_last/block_within_32bit/pages_checked/violations/effective_addresses`），并验证溢出判定与既有 C 前置检查 `pa > UINT64_MAX - size` 等价。
- 具体数值断言：
  - `dma_pa=0x100000000 - 0x42000`（末字节 `0xffffffff`）安全；`dma_pa=0x100000000 - 0x42000 + 1`（末字节 `0x100000000`）不安全（此时四个字段地址仍 `<4G`，证明必须检查整块末字节而非只看字段地址）。
  - `CAP_64AS=0`、`dma_pa=0x100000000` 时违规字段为 `prdt_bounce_addr, utmrl_base, utrd_ucd_base, utrl_base`，截断别名分别为 `0x2000, 0x400, 0x1000, 0x0`；同一地址在 `CAP_64AS=1` 无违规且保留完整 64 位值。
  - `dma_pa=0xfffff000` 时仅 `prdt_bounce_addr, utrd_ucd_base` 违规，截断为 `0x1000`/`0x0`；`dma_pa=0xffffffff - size + 1`（`UINT64_MAX - size` 的相邻溢出点）返回 `status="overflow"` 而非回绕。
  - 物理 RAM 窗口 `0x80000000 + 0xbe000000` 有 `0x3e000000` 字节位于 `≥4 GiB`。
- 变异负例（6 个）：仅查起始地址漏跨 4G、`_H/字段`低 32 位截断掩盖高地址、C `uint64_t` 加法回绕、字段清单漏 `prdt_bounce_addr`、忽略 `CAP_64AS` 门控、`<` 误判精确 `0xffffffff` 安全端点；均断言变异输出与正确模型不同。
- 验证命令（均使用干净环境前缀，见证据目录 `commands.txt`）：
  - `env -i ... /usr/bin/python3 -m unittest -v tests.test_ufs_dma_boundary_model`
  - 新文件 `git add` 后 `env -i ... ./tools/check`
  - `env -i ... python3 tools/tasks validate` / `python3 tools/evidence --check --evidence-dir <evidence-root>`
  - `git diff --name-status main...HEAD` 确认恰好 2 个 `A`，`git status --porcelain` 干净。

## 7. 未测项与 open items

1. **UFSHCI 规范对 `CAP_64AS=0` 非零高位写入的具体硬件行为**：pinned `ufshci.h`/`ufshcd.c` 只提供 Linux 通过 32 位 DMA mask 规避的实现，不能证明硬件是忽略、保留位报错还是未定义；保守以整块 `<4 GiB` 处理（见 §2.2）。若主控需要规范原文，需补 UFSHCI 规范文档/真机寄存器实验（本卡不触机）。
2. **真机 `CAPABILITIES` 的 `CAP_64AS` 实际值**、`VERSION` 实际值与 UFSHCI 版本行为：当前只按 pinned Linux qcom 变体固定 HCI 2.0 与 `ufshci.h` 位定义推理，无真机读取证据。
3. **XNU system IOMapper 路径**：当前 SM8150 无 SMMU/IOMMU 驱动，预期 `IOMapper::gSystem == NULL`，但 pinned `IOBufferMemoryDescriptor.cpp:277-284` 在 mapper 存在时把 `highestMask` 清零并设置 `mapSpec.numAddressBits`；该情况下 `bmd->getPhysicalAddress()` 返回值是否仍保证 `<4 GiB` 未在本卡验证（推荐方案在 glue 加显式 `<4 GiB` 复核可兜底拒绝）。
4. **真机 `real_phys_size`**：`board.toml [memory] xnu_owned_size = 0xbe000000` 为 `spec:docs/ARCHITECTURE.md#A.1` 暂定值，`physical_ram = "bootloader-reported"`，需后续真机/内存证据替换；本卡给出任意 `real_phys_size` 的区间公式。
5. **后续实施卡未做**：不修改驱动源码/头文件/tests/board.toml/XNU 补丁；不执行 XNU 内核 CI 重编译或 `xnu-tree sync/verify/export`；不接触设备、不执行 `tools/device`/`fastboot`/`adb`；不合并 `main`、不 push、不打 tag。
