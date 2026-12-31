# 当前状态

> 更新时间：2026-12-31
> 阶段：**M0 已验收；M1 Gate 未通过（T-M1-16 待 retry-10）；M2 主机侧任务完成但 M2 Gate 未通过**。

本页只保留一屏当前状态与行动入口。任务队列与任务卡见 [`docs/TASKS.md`](TASKS.md)（由 `tools/tasks generate` 生成，卡片在 `docs/tasks/`）；完整历史状态与变更记录原样归档在 [`docs/archive/status-2026-12.md`](archive/status-2026-12.md)。

## 当前阻塞与需要用户操作的事

1. **手机恢复 fastboot**：手机在 retry-9 后若仍处于玫瑰 `XNU_START_ENTRY` halt 状态，需要用户长按**电源+音量下 10–15 s** 重进 fastboot（恢复后可用 `./tools/device state` 只读确认）；随后由主控执行 retry-10 单次 RAM-only `fastboot boot`（临时启动，不写闪存）。
2. **retry-10 就绪镜像（布局修复版）**：32 MiB L2 block 同余布局修复提交 `1d515c6`（`kernel_offset=0xF84000`、`kernel_base=0x81004000`、`xnu_virt_base=0xfffffe0006000000`）；镜像 5,718,016 B，路径 `artifacts/m1-ram-align/boot-daily-run1/`，sha256 `24e3350441663628e4c95abe52c46bae577e7358c9effcc820b2dbbae70934a1`。
3. **直通链收缩背景（`601969e`）**：设备引导链已收缩为 `boot/device → boot/darwin fixed-profile → XNU`（menu/UEFI runtime 移出设备关键路径，stage1 state 2192 B）。`601969e` 重建镜像位于 `artifacts/m1-direct/boot-daily-run1/`（5,713,920 B，sha256 `5a55d11c92bd65f020d7b03f1766666b922d1b3631d839546e44f5cf30f79a92`）；重进 fastboot 后由主控按已登记 manifest 选定单次 RAM-only 重试镜像并单次执行、失败即停。
4. **M2 设备侧等待**：M2 剩余真机 Gate 验证 `T-M2-16` 依赖手机恢复、`T-M1-16` 通过及用户授权（持久写闪存另需明确确认）。

## 当前验证基线与已知限制

- 裸机 `RAPHAEL` 机器配置内核（T-M1-35，实现 `245a1e9`）已替代 KDK 预编译 `start.o`（消除 VMAPPLE PAC HVC 自旋）；kernel CI run `52875929901` 成功，`kernel.macho` sha256 `590949c0…`（13.6 MB，开源 `start.s` 入口，`hvc=0`）。
- `boot/adt` CPU facts 修复 `2ba34b7` 已落地（`timebase=19200000`、8 CPU 节点与来源化 MPIDR/`cpu0_max`）。
- retry-9 根因：开源 `start.s` 在 16 KiB 页粒度下建立 32 MiB L2 block，要求 `kernel_base` 与 `kernel_text_vmaddr` 块内偏移同余；旧布局不同余导致开 MMU 后返回地址错位，已由 `1d515c6` 修复。
- 根卷与 runtime：rootfs 改动唯一入口为 `runtime/overlay.toml`；底包/Recovery/Userland 构建仅完成主机与 macOS CI 验证，真机挂载、`launchd`/AMFI、Safari/工具实机表现尚未验收。
- Userland 工具链方案 B：macOS CI runner Xcode iPhoneOS SDK 路径（`macos-15-intel` / `--xcode-sdk`）已由 `T-M2-19` 打通，`T-M2-10` 工具链 pin 与宿主构建框架已落地，支撑 `T-M2-02`/`T-M2-11`/`T-M2-12` 源码构建（真机执行与 AMFI 验证留 `T-M2-16`）。
- 子系统 manifest：`core-kernel`、`cpu`、`display`、`platform`、`storage`、`touch`、`usb`、`gpu` 8 个当前状态均为 `porting`（详见 [`docs/SUBSYSTEMS.md`](SUBSYSTEMS.md) 与各 `kernel/subsystems/*/manifest.toml`）。
- GPU B1 主机侧推进（不改 M1/M2/M3 Gate 未通过口径）：ADR-0004 已按用户决定修订为 B1（`6caf9f0`）；`T-FW-06` 外部模块 CI/manifest 按单一 profile 构建已落地（`kernel.yml` L3 `52932592804`）；`T-M3-PRE-01`/`T-M3-PRE-02` 预研与 iOS 18.7.8 Metal/`MTLCompiler` 静态取证已验收（`e51fe1a`）；`T-M3-PRE-03` 单环 GPU 核心模块仅进 `debug` 并通过 L3 `kernel.yml` `52941899752` 与 `host.yml`（daily 不含它）；真机 a640 revision/preemption 取证 `T-M3-PRE-04` 按用户决定延后至 M1 Gate 与设备就绪后。
- B1 后续主机小卡已验收（均未进 daily/未触机）：`T-FW-07` `fetch-inputs` 支持 `turnipmetal` 归档 sha256+size 校验；`T-M3-PRE-06` 插件 C ABI 头与 `.bundle` 打包契约；`T-M3-PRE-05` 把 MIT `ArmSmmu4KPaged` 纯 C 页表核心（无 libc、`nm -u=0`）引入 `gpu-core` 并通过 L3 `kernel.yml` `52954508129` 与 `host.yml`；`T-M3-PRE-07` 已合入自研 IOVA 区间分配器与 `ArmSmmu4KPaged` 纯 C 桥接（仍 debug-only，`daily` 仍 27 objects/13 modules，L3 `kernel.yml` `52976471448` 与 `host.yml` `52976471619` 通过，纯主机无 SMMU MMIO/真机验证）。
- 已知 pre-mortem 高优先未闭合项：GICv3/timer 路由、PSCI 从核接通、physmap 对齐 padding（已主机证明缺陷，补丁待 retry-10 后实施，`T-M1-PRE-02`）；早期日志盲区已完成主机取证（`T-M1-PRE-03`：`arm_vm_init` 后 TTBR0 失效需 `ml_io_map`、无已证空闲 UART、无 `/pram` 时 paniclog 不落盘，提案常开屏幕日志栏未实施）；UFS DMA>4G 已完成主机取证（`T-M2-PRE-01`：当前隐式靠 `IOMallocContiguous` 内部 `physicalMask` 限低 32 位，驱动缺显式 `CAP_64AS`/`<4G` 校验与 `dma_free` 释放回调，实施提案待 retry-10 后立卡）；GIC/PSCI 硬件适配仍待后续，详见 [`docs/PRE-MORTEM.md`](PRE-MORTEM.md)。
- Gate 与验证分层：低层未过不得宣称高层通过；L5 真机 RAM 冒烟未过不得宣称 M1/M2 Gate 通过；任何 L6 持久写入须用户显式确认与回退方案（规则见 `AGENTS.md` 与 `docs/ARCHITECTURE.md` 第 10 节）。
- 工程框架阶段 0+1 优化已落地（T-FW-01～05）：`./tools/check` 并行化（827 tests 全绿、约 35s，原 340s；测试数对账防漏跑）；设备全局文件锁 `/tmp/raphael-device.lock` 与 `tools/worktree` 并行基础设施就绪并放开 worktree 并行规则；任务卡 `docs/tasks/` 为唯一来源、`TASKS.md` 生成化、`SUBSYSTEMS` 块由 `tools/evidence` 维护并接入 `host.yml`；新增 `tools/device ram-boot --observe` 早期观测（真机 L5 待 retry-10 择机实测）；`xnu-tree verify` 补丁树哈希仍为 `0e38f718…` 未变。

## 待取证项指引

- `board.toml` 外设与真机行为待取证项已登记在各子系统 `kernel/subsystems/*/manifest.toml`（`limits`/`next_action`）及对应 `docs/subsystems/<name>.md`；原“待取证项（board.toml）”完整清单与逐轮证据索引见 [`docs/archive/status-2026-12.md`](archive/status-2026-12.md)（`## 待取证项（board.toml）`）与 `调试记录/` 本机证据目录。
