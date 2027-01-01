# 当前状态

> 更新时间：2027-01-01（基线含 2026-12-31）
> 阶段：**M0 已验收；M1 Gate 未通过（已跨过 bringup 定位到偷 `vm_pages` 时 `pmap_tt_allocate` 页表页分配 `VM_PAGE_WAIT` 死等，`T-M1-PRE-10`/`T-M1-PRE-11`/`T-M1-58` 三线并行攻坚）；M2 主机侧任务完成但 M2 Gate 未通过**。

本页只保留一屏当前状态与行动入口。任务队列与任务卡见 [`docs/TASKS.md`](TASKS.md)（由 `tools/tasks generate` 生成，卡片在 `docs/tasks/`）；完整历史状态与变更记录原样归档在 [`docs/archive/status-2026-12.md`](archive/status-2026-12.md)。

## 当前阻塞与需要用户操作的事

1. **手机当前在 `fastboot`**（2027-01-01 夜间 5 次 RAM-only 启动均由 30s 硬件看门狗自动回 fastboot 并经队列 `state` 复核；若后续掉出需重新进入仍须用户长按**电源+音量下 10–15 s**）。
2. **retry-10 已执行且越过 retry-9 玫瑰卡点（但未过 M1 Gate）**：2026-12-31 选用直通链镜像 `m1-direct`（`601969e`）RAM-only `fastboot boot` 成功（零闪存写入、rollback `25b785d2…` 未变）。
   - 镜像与布局：`artifacts/m1-direct/boot-daily-run1/`，5,713,920 B，sha256 `5a55d11c92bd65f020d7b03f1766666b922d1b3631d839546e44f5cf30f79a92`；已含 `1d515c6` 对齐修复，布局参数 `kernel_offset=0xF84000`、`kernel_base=0x81004000`、`xnu_virt_base=0xfffffe0006000000`。
   - 屏幕阶段（30fps 摄像头）：boot chain 白→黄→青→绿→浅绿全过 → `start.s` 满屏 `XNU_START_ENTRY` 玫瑰填充 → `t≈6.93s` 起稳定纯蓝 `XNU_BOOT_ARGS`（`arm_init` 入口），无故障网格、未自动重启。
   - 主机观测与证据：90s 内 0 新 USB、无 `0525:a4a1` USB ECM、UDP 5140 为 0，未到 `bsd_init` `net_init_run()`。证据 `调试记录/2026-12-31-m1-ram-smoke-retry10b/` 与首次 `调试记录/2026-12-31-m1-ram-smoke/`。
   - 自动回 fastboot 调试镜像 L5 已验证（仅自动回 fastboot 项通过，M1 Gate 仍未通过）：`artifacts/m1-guard-debug/boot-debug-guard-run1/boot-raphael-debug-device-0.1.0.img`（5,730,304 B，sha256 `ae230e6c91e4538aefb93580f3014d16966cffb3d4fc7761db523fbcf55b8fc2`）。跳 XNU 前武装 PON `bootloader` spare 与 30s 硬件看门狗，`daily` 默认链 sha256 不变；2027-01-01 经 `queue-run` 实测蓝屏卡死后约 `t=61.6s` 自动回 fastboot（无需按键，`调试记录/2027-01-01-guard-l5-fastboot-return/`），内核仍停在 `arm_init` 蓝标后（0 UDP）。
   - 未用参考/回退镜像 `m1-ram-align`：`artifacts/m1-ram-align/boot-daily-run1/`（5,718,016 B，sha256 `24e3350441663628e4c95abe52c46bae577e7358c9effcc820b2dbbae70934a1`）。
3. **蓝标后卡点已定位并修复根因（2027-01-01 夜间自动 5 轮）**：`boot/adt` 从 D22AP 模板生成的 kernel.adt 保留 90 个 Apple placeholder 属性（32 位 length 的 bit31 标志；根属性 `regulatory-model-number` 长度 `0x80000011`），XNU `SecureDT`（`pexpert/gen/device_tree.c`）按原始 length 做边界检查越出 `DTEnd` 在 console 前 panic（屏幕保持蓝屏到看门狗复位）。修复 `ad7c515`（cherry-pick 自 `15c9e33`，`boot/adt/adtlib.py` 清 bit31 保留值与长度 + 回归测试），真机验证 `pe_identify_machine()` 与 `PE_init_platform(FALSE)` 全流程通过；新卡点收敛到 `configure_misc_apple_regs(true)` 之后 → `ml_parse_cpu_topology()` 返回之前，下一步细分该函数。
4. **定位到 `pmap_tt_allocate` 页表页分配死等，三线并行（`T-M1-PRE-10`/`PRE-11`/`T-M1-58` doing）**：正式 `core/0008` 已跑通 bringup，看门狗保留使卡死后自动回 `fastboot`（零按键）。`exp24-pvtrace`（`T-M1-57`）真机读到 `code=9`（`pmap_tt_allocate` 的 `pmap_pages_alloc_zeroed` 循环前）、`val8=30`（`iter>>2=30` 即第 ~120–123 次迭代），`code=10/11` 与外层重试码 `5/6` 均未出现——映射至第 ~120 页缺 L3 页表进入 `pmap_expand`，页表页分配走 `VM_PAGE_WAIT` 死等（VM 空闲页未释放且调度器未启动）。`T-M1-PRE-10`（已 done）实锤根因：guard 色带反复 `ml_io_map` 把 `virtual_space_start` 推到 126.11 MiB，离 128 MiB 预建 L3 边界只剩 121 页，第 122 次映射越界进 `vm_page_grab` 热自旋；`main` 无 guard 色带预算仅约 58 MiB 本不会触发。`T-M1-58`（正式 `printf` 回放 `core/0009`）已合入 `main`（done）。当前 `T-M1-59`（doing）在观测分支验证预建 L3 窗口 +32 MiB（方案 B，`core/0010`），并与 `T-M1-PRE-11`（后段预研）并行。M1 Gate 未通过。
5. **预研卡全部收口**：`T-M1-PRE-04`（GICv3/timer）、`PRE-05`（PSCI/SMP）、`PRE-06`（UFS 上电）、`PRE-07`（`arm_vm_init` MMU 几何）、`PRE-08`（USB/UDP 日志）、`PRE-09`（`arm_vm_init` 后启动序列与 `cpus` 阶梯）均已验收合并入本地 `main` 并标 `done`。
6. **M2 设备侧等待**：M2 剩余真机 Gate 验证 `T-M2-16` 依赖 `T-M1-16` 通过及用户授权（持久写闪存另需明确确认）。

## 当前验证基线与已知限制

- 裸机 `RAPHAEL` 机器配置内核（T-M1-35，实现 `245a1e9`）已替代 KDK 预编译 `start.o`（消除 VMAPPLE PAC HVC 自旋）；kernel CI run `52875929901` 成功，`kernel.macho` sha256 `590949c0…`（13.6 MB，开源 `start.s` 入口，`hvc=0`）。
- `boot/adt` CPU facts 修复 `2ba34b7` 已落地（`timebase=19200000`、8 CPU 节点与来源化 MPIDR/`cpu0_max`）。
- retry-9 根因：开源 `start.s` 在 16 KiB 页粒度下建立 32 MiB L2 block，要求 `kernel_base` 与 `kernel_text_vmaddr` 块内偏移同余；旧布局不同余导致开 MMU 后返回地址错位，已由 `1d515c6` 修复。
- 根卷与 runtime：rootfs 改动唯一入口为 `runtime/overlay.toml`；底包/Recovery/Userland 构建仅完成主机与 macOS CI 验证，真机挂载、`launchd`/AMFI、Safari/工具实机表现尚未验收。
- Userland 工具链方案 B：macOS CI runner Xcode iPhoneOS SDK 路径（`macos-15-intel` / `--xcode-sdk`）已由 `T-M2-19` 打通，`T-M2-10` 工具链 pin 与宿主构建框架已落地，支撑 `T-M2-02`/`T-M2-11`/`T-M2-12` 源码构建（真机执行与 AMFI 验证留 `T-M2-16`）。
- 子系统 manifest：`core-kernel`、`cpu`、`display`、`platform`、`storage`、`touch`、`usb`、`gpu` 8 个当前状态均为 `porting`（详见 [`docs/SUBSYSTEMS.md`](SUBSYSTEMS.md) 与各 `kernel/subsystems/*/manifest.toml`）。
- GPU B1 主机侧推进（不改 M1/M2/M3 Gate 未通过口径）：ADR-0004 已按用户决定修订为 B1（`6caf9f0`）；`T-FW-06` 外部模块 CI/manifest 按单一 profile 构建已落地（`kernel.yml` L3 `52932592804`）；`T-M3-PRE-01`/`T-M3-PRE-02` 预研与 iOS 18.7.8 Metal/`MTLCompiler` 静态取证已验收（`e51fe1a`）；`T-M3-PRE-03` 单环 GPU 核心模块仅进 `debug` 并通过 L3 `kernel.yml` `52941899752` 与 `host.yml`（daily 不含它）；真机 a640 revision/preemption 取证 `T-M3-PRE-04` 按用户决定延后至 M1 Gate 与设备就绪后。
- B1 后续主机小卡已验收（均未进 daily/未触机）：`T-FW-07` `fetch-inputs` 支持 `turnipmetal` 归档 sha256+size 校验；`T-M3-PRE-06` 插件 C ABI 头与 `.bundle` 打包契约；`T-M3-PRE-05` 把 MIT `ArmSmmu4KPaged` 纯 C 页表核心（无 libc、`nm -u=0`）引入 `gpu-core` 并通过 L3 `kernel.yml` `52954508129` 与 `host.yml`；`T-M3-PRE-07` 已合入自研 IOVA 区间分配器与 `ArmSmmu4KPaged` 纯 C 桥接（仍 debug-only，`daily` 仍 27 objects/13 modules，L3 `kernel.yml` `52976471448` 与 `host.yml` `52976471619` 通过，纯主机无 SMMU MMIO/真机验证）。
- 夜间自动调试工具链已闭环并真机验证：`T-M1-36` 看门狗核心、`T-FW-08` `queue-run` 执行器、`T-M1-37` `debug` guard 接线均合入 `main`；2027-01-01 单次 L5 确认蓝屏卡死后约 `t=61.6s` 自动回 fastboot（`调试记录/2027-01-01-guard-l5-fastboot-return/`），夜间 5 轮 RAM-only 实验（共 5 次 `ram-boot` + 6 次 `state`）全部自动恢复，记录见 `调试记录/overnight-2027-01-01/JOURNAL.md`。
- ADT placeholder 修复 `ad7c515` 已在 `main`（cherry-pick 自夜间分支 `15c9e33`；`tests.test_boot_adt` 含回归测试，真机验证 `pe_identify_machine`/`PE_init_platform` 通过）；实验分支 `feat/overnight-m1-guard`（`239d020`）的纯观测色带插桩补丁 `core/0007` 不合并 `main`。重建 daily 镜像时 ADT 注入哈希将变化，需按流程同步基线。
- 已知 pre-mortem 高优先未闭合项：GICv3/timer 路由、PSCI 从核接通、physmap 对齐 padding（已由 `T-M1-39` 落地 `core/0007` 合入 `main`，真机未测）；早期日志盲区已完成主机取证（`T-M1-PRE-03`：`arm_vm_init` 后 TTBR0 失效需 `ml_io_map`、无已证空闲 UART、无 `/pram` 时 paniclog 不落盘，提案常开屏幕日志栏未实施）；UFS DMA>4G 防护已落地（`T-M2-20`：backend `CAP_64AS` 门控 `<4G` 校验 + `dma_free` 释放回调与 glue `<4G` 复核已合入 `main`，真机未测）；GIC/PSCI 硬件适配仍待后续，详见 [`docs/PRE-MORTEM.md`](PRE-MORTEM.md)。
- Gate 与验证分层：低层未过不得宣称高层通过；L5 真机 RAM 冒烟未过不得宣称 M1/M2 Gate 通过；任何 L6 持久写入须用户显式确认与回退方案（规则见 `AGENTS.md` 与 `docs/ARCHITECTURE.md` 第 10 节）。
- 工程框架阶段 0+1 优化已落地（T-FW-01～05）：`./tools/check` 并行化（827 tests 全绿、约 35s，原 340s；测试数对账防漏跑）；设备全局文件锁 `/tmp/raphael-device.lock` 与 `tools/worktree` 并行基础设施就绪并放开 worktree 并行规则；任务卡 `docs/tasks/` 为唯一来源、`TASKS.md` 生成化、`SUBSYSTEMS` 块由 `tools/evidence` 维护并接入 `host.yml`；新增 `tools/device ram-boot --observe` 早期观测（已在 retry-10 真机实测观测与抓帧能力；M1 L5 冒烟整体未通过）；`xnu-tree verify` 补丁树哈希仍为 `0e38f718…` 未变。

## 待取证项指引

- `board.toml` 外设与真机行为待取证项已登记在各子系统 `kernel/subsystems/*/manifest.toml`（`limits`/`next_action`）及对应 `docs/subsystems/<name>.md`；原“待取证项（board.toml）”完整清单与逐轮证据索引见 [`docs/archive/status-2026-12.md`](archive/status-2026-12.md)（`## 待取证项（board.toml）`）与 `调试记录/` 本机证据目录。
