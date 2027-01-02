# 任务看板（TASKS）

> 本文件由 `tools/tasks generate` 根据 `docs/tasks/**` 下的任务卡自动生成，请勿手工编辑；状态变更请改对应任务卡后由主控运行 `tools/tasks generate`。
> 架构依据：[`ARCHITECTURE.md`](ARCHITECTURE.md) 第 10 节；一屏高层状态：[`STATUS.md`](STATUS.md)；子系统状态：[`SUBSYSTEMS.md`](SUBSYSTEMS.md)。

任务卡（`docs/tasks/<Area>/<ID>.md`）是任务范围、依赖、验收标准与状态的唯一机器可读来源；本文件只是由卡片生成的紧凑索引。

---

## 1. 工作流与规则

1. 用户在**主控会话**索取任务；主控给出任务 ID、任务卡路径（`docs/tasks/<Area>/<ID>.md`）与执行提示（见下方精简开场模板）。
2. 执行会话只做该任务卡声明的范围，不跨任务扩展；发现范围过大立即停下报告，由主控拆成子任务。
3. 执行会话结束前：运行验收命令（含 `./tools/check`）、在指定 worktree/分支本地提交（是否 push 按主控派发指令），并返回固定报告。
4. 用户回到主控会话报告“任务 ID + 结果 + commit/证据路径”；主控检查分支 `git log`/`git diff`、验收命令与证据，合并到 `main` 后才验收并更新任务卡状态。
5. **worktree 并行开发 + 设备锁串行**：多个执行会话可在各自独立 git worktree（经 `./tools/worktree add <name>` 创建，默认在仓库外 `../worktrees/<name>`，分支 `feat/<任务ID>`）并行开发不同任务；同一任务/模块声明路径不得被两个执行会话同时修改；`main` 合并、验收与任务卡状态更新只由主控执行。触机操作必须经 `./tools/device`（内置跨 worktree 排他文件锁 `/tmp/raphael-device.lock`）串行执行，需要排队时传 `--wait-lock <秒>`，禁止绕过锁直接裸跑 `fastboot` 触机命令；设备操作不可并行。
6. 状态值：`todo`（待派发）· `doing`（已派发，执行中）· `review`（执行完成，待主控验收）· `done`（已验收，卡片须含 commit 或证据）· `blocked`（有明确阻塞）。
7. **任务卡是唯一状态来源**：执行会话**不直接改生成的 `docs/TASKS.md`**，也不改他人任务卡；主控在验收合并后修改 `docs/tasks/<Area>/<ID>.md` 的 `- **状态**` 行，运行 `python3 tools/tasks validate` 与 `python3 tools/tasks generate` 重新生成看板，并在合并任务后由主控执行 `tools/evidence --write-subsystems-md` 刷新子系统状态生成块。
8. 每个任务必须满足：`./tools/check` 通过、新增测试能抓到缺陷、无私有/敏感内容入库、证据可追溯；否则退回执行会话或记为 `blocked`。
9. 校验命令：`python3 tools/tasks validate --check-board`（卡片合法 + 看板与生成器输出一致）；查看队列：`python3 tools/tasks list --active`。

### 执行会话开场模板（最小上下文）

```text
工作目录：<本任务专属 worktree 绝对路径>
所有会话必读：AGENTS.md（按需加载 skill raphael-ios18-dev）。
执行任务：<任务 ID 与标题>
任务卡：docs/tasks/<Area>/<ID>.md
加读：仅自己的那张任务卡文件，以及卡内指定的源码、module.json、manifest.toml、README。
按需选读：docs/STATUS.md（一屏摘要）、docs/ARCHITECTURE.md 对应章节、docs/subsystems/<name>.md、boards/raphael/board.toml 相关小节。
规则：不直接改 docs/TASKS.md 或他人任务卡；不宣称未通过的 Gate；触机只走 ./tools/device；完成后本地提交并返回固定报告。
```

### 并行执行会话补充规则

- 并行执行会话在 `tools/worktree add` 创建的独立 worktree 中工作（开场模板工作目录为该 worktree 绝对路径），分支为 `feat/<任务ID>`。
- 执行会话只改任务卡声明的代码/测试、任务允许的证据记录与明确授权的源文件；共享状态索引与看板由主控在合并后统一更新并跑全量 `./tools/check`。
- 所有手机操作一律调用 `./tools/device` 子命令利用其设备锁互斥；禁止手写并行轮询 `fastboot` 的临时脚本。

### 执行会话返回报告模板

```text
任务：<任务 ID>
结果：完成 / 阻塞 / 失败
提交：<commit sha>
验证：<执行的命令与结果，例如 ./tools/check 全绿>
证据/产物：<文件路径、CI run、日志/截图路径>
未测/遗留：<...>
```

---

## 2. 活动任务（todo / doing / review / blocked）

| ID | 标题 | 状态 | 卡片 | 依赖 |
| --- | --- | --- | --- | --- |
| T-M1-15 | M1 最小 recovery 诊断载荷（init/网络/SSH） | blocked | [卡片](tasks/M1/T-M1-15.md) | T-M1-13, T-M1-14 |
| T-M1-16 | M1 RAM 启动冒烟与 Gate 证据 | doing | [卡片](tasks/M1/T-M1-16.md) | T-M1-04, T-M1-09, T-M1-10, T-M1-11, T-M1-12, T-M1-13, T-M1-14, T-M1-23, T-M1-24, T-M1-25, T-M1-26, T-M1-PRE-01 |
| T-M2-16 | M2 真机 RAM/持久验证与 Gate 证据 | todo | [卡片](tasks/M2/T-M2-16.md) | T-M2-01, T-M1-16 |
| T-M2-23 | UFS SCSI CDB核心 | doing | [卡片](tasks/M2/T-M2-23.md) | T-M2-05 |
| T-M3-07 | Wi-Fi扫描关联状态机 | doing | [卡片](tasks/M3/T-M3-07.md) | T-M3-06 |
| T-M3-PRE-04 | 真机 Adreno 640 revision/patchid 与 preemption 能力只读取证（延后卡） | todo | [卡片](tasks/M3/T-M3-PRE-04.md) | T-M1-16 |

---

## 3. 里程碑总表、Gate 追踪与风险登记

各里程碑总看板表格与 Gate 勾选清单完整保存在以下文件（不在本索引重复展开）：

- M0：[总看板与 Gate 追踪](tasks/M0/README.md)
- M1：[总看板与 Gate 追踪](tasks/M1/README.md) · [M1 待决/风险登记](tasks/M1/RISKS.md)
- M2：[总看板与 Gate 追踪](tasks/M2/README.md)

---

## 4. 已验收任务汇总（done：143）

| ID | 标题 | 卡片 |
| --- | --- | --- |
| T-M0-01 | 文档口径同步 + `VERSION` | [卡片](tasks/M0/T-M0-01.md) |
| T-M0-02 | `pins/*.toml` 源锁定 | [卡片](tasks/M0/T-M0-02.md) |
| T-M0-03 | `board.toml` 核心 schema 与校验 | [卡片](tasks/M0/T-M0-03.md) |
| T-M0-04 | `board.toml` 外设字段与来源 | [卡片](tasks/M0/T-M0-04.md) |
| T-M0-05 | `tools/xnu-tree` sync/verify/export 原型 | [卡片](tasks/M0/T-M0-05.md) |
| T-M0-06 | `tools/fetch-inputs` | [卡片](tasks/M0/T-M0-06.md) |
| T-M0-07 | `tools/build` preflight + runtime 最小骨架 | [卡片](tasks/M0/T-M0-07.md) |
| T-M0-08 | macOS CI：vanilla XNU + hello 外部模块链接 spike | [卡片](tasks/M0/T-M0-08.md) |
| T-M0-09 | `boot/pack` 最小 Android boot v2 打包器 | [卡片](tasks/M0/T-M0-09.md) |
| T-M0-10 | `boot/adt` 最小 ADT 生成器 | [卡片](tasks/M0/T-M0-10.md) |
| T-M1-01 | profiles/bootargs/子系统清单与校验规则 | [卡片](tasks/M1/T-M1-01.md) |
| T-M1-02 | 驱动模块框架与主机测试/CI 扩展 | [卡片](tasks/M1/T-M1-02.md) |
| T-M1-03 | `power-policy` 可移植策略模块 | [卡片](tasks/M1/T-M1-03.md) |
| T-M1-04 | `tools/device` 只读骨架 | [卡片](tasks/M1/T-M1-04.md) |
| T-M1-05 | Boot 交接契约与 `boot/menu` 选择器 | [卡片](tasks/M1/T-M1-05.md) |
| T-M1-06 | `boot/stage0` 最小入口 | [卡片](tasks/M1/T-M1-06.md) |
| T-M1-07 | `boot/uefi` 最小环境 | [卡片](tasks/M1/T-M1-07.md) |
| T-M1-08 | `boot/darwin` 最小交接 | [卡片](tasks/M1/T-M1-08.md) |
| T-M1-09 | `tools/build boot` 与引导链集成打包 | [卡片](tasks/M1/T-M1-09.md) |
| T-M1-10 | `platform`：SPMI/PMIC/PON/RTC 最小驱动 | [卡片](tasks/M1/T-M1-10.md) |
| T-M1-11 | `platform`：最小时钟/RPMh | [卡片](tasks/M1/T-M1-11.md) |
| T-M1-12 | `cpu`：PSCI 8 核 bring-up | [卡片](tasks/M1/T-M1-12.md) |
| T-M1-13 | `storage`：UFS + HFS+ 只读根卷 | [卡片](tasks/M1/T-M1-13.md) |
| T-M1-14 | `usb`：DWC3 device + CDC-ECM + 内核日志 UDP | [卡片](tasks/M1/T-M1-14.md) |
| T-M1-17 | 引导链主机端到端集成与 stage0 payload 生成 | [卡片](tasks/M1/T-M1-17.md) |
| T-M1-18 | DarwinLoader → XNU `boot_args` 映射与入口 ABI 适配 | [卡片](tasks/M1/T-M1-18.md) |
| T-M1-19 | 真机 boot/ABL 布局只读取证（boot v2/加载地址/AVB） | [卡片](tasks/M1/T-M1-19.md) |
| T-M1-20 | `boot/pack` Android boot v0/v2 支持与 `board [boot]` 事实消费 | [卡片](tasks/M1/T-M1-20.md) |
| T-M1-21 | `tools/device` 受控 `ram-boot`（RAM 启动，不写闪存） | [卡片](tasks/M1/T-M1-21.md) |
| T-M1-22 | M1 启动初始化序列 host 集成测试（platform/clock/CPU/UFS/USB 后端串接） | [卡片](tasks/M1/T-M1-22.md) |
| T-M1-23 | 真机引导镜像布局与 ABL→引导链入口集成 | [卡片](tasks/M1/T-M1-23.md) |
| T-M1-24 | XNU 内核启动适配与 `platform`/`clock`/`cpu` 真机后端胶水 | [卡片](tasks/M1/T-M1-24.md) |
| T-M1-25 | XNU UFS/HFS+ 只读根卷内核胶水 | [卡片](tasks/M1/T-M1-25.md) |
| T-M1-26 | XNU USB DWC3/CDC-ECM 胶水与 UDP 5140 内核日志 | [卡片](tasks/M1/T-M1-26.md) |
| T-M1-27 | 引导链 XNU 镜像布局修复 | [卡片](tasks/M1/T-M1-27.md) |
| T-M1-28 | ABL boot handoff 兼容修复（appended FDT 单变量 + 证据化镜像布局） | [卡片](tasks/M1/T-M1-28.md) |
| T-M1-29 | RAPHAEL-specific FDT 生成/叠加与镜像构建（FDT 兼容性单变量） | [卡片](tasks/M1/T-M1-29.md) |
| T-M1-30 | Post-handoff 早期可观测性：root mount 前 USB 内核日志通道/阶段诊断 | [卡片](tasks/M1/T-M1-30.md) |
| T-M1-31 | 早期 framebuffer 阶段色标 | [卡片](tasks/M1/T-M1-31.md) |
| T-M1-32 | Post-cyan 定位：boot chain 异常向量/更细阶段 + XNU arm_init 早期色标 | [卡片](tasks/M1/T-M1-32.md) |
| T-M1-33 | BGRX 色序修正与异常屏显 | [卡片](tasks/M1/T-M1-33.md) |
| T-M1-34 | XNU `start.s` 最早阶段色标（BGRX 新 kernel）+ XNU 早期停滞定位 | [卡片](tasks/M1/T-M1-34.md) |
| T-M1-35 | 裸机 RAPHAEL XNU 机器配置（去 KDK/VMAPPLE）与无 KDK 内核构建 | [卡片](tasks/M1/T-M1-35.md) |
| T-M1-36 | platform RAM 自动回 fastboot 看门狗核心 | [卡片](tasks/M1/T-M1-36.md) |
| T-M1-37 | debug RAM 看门狗自动回 fastboot 接线 | [卡片](tasks/M1/T-M1-37.md) |
| T-M1-38 | M1 iteration 6 ml_parse_cpu_topology 内部色带插桩定位产物 | [卡片](tasks/M1/T-M1-38.md) |
| T-M1-39 | physmap 对齐 padding XNU 最小补丁实施 | [卡片](tasks/M1/T-M1-39.md) |
| T-M1-40 | 引导链展平 Mach-O 链式指针重定位修复（LC_DYLD_CHAINED_FIXUPS） | [卡片](tasks/M1/T-M1-40.md) |
| T-M1-41 | `arm_vm_init` 窗口插桩与链式重定位基线 RAM-only 产物 | [卡片](tasks/M1/T-M1-41.md) |
| T-M1-42 | ADT `/chosen` 注入二进制 `random-seed` 修复 `early_random` 种子 panic | [卡片](tasks/M1/T-M1-42.md) |
| T-M1-43 | `arm_vm_init` 返回后至 `PE_init_printf` 窗口语句与 `kprintf` 色带插桩 | [卡片](tasks/M1/T-M1-43.md) |
| T-M1-44 | `bar_low(3)`→`bar_low(4)` 前段窗口 16 格低 VA 插桩定位确定性回归 | [卡片](tasks/M1/T-M1-44.md) |
| T-M1-45 | 保留前段低 VA 保护锚点，细拆 `kprintf`/`os_log_with_args` 窗口 | [卡片](tasks/M1/T-M1-45.md) |
| T-M1-46 | 实验分支验证提前 `kprintf`（`PE_kputc==NULL`）假设与 24 格前后段联测 | [卡片](tasks/M1/T-M1-46.md) |
| T-M1-47 | OSLog 就绪前跳过 kprintf 实验 | [卡片](tasks/M1/T-M1-47.md) |
| T-M1-48 | Formal XNU core/0008 patch for OSLog-safe early kprintf | [卡片](tasks/M1/T-M1-48.md) |
| T-M1-49 | core/0008 kprintf 缓存回放集成 | [卡片](tasks/M1/T-M1-49.md) |
| T-M1-50 | exp17-bootstrap 插桩细分 bringup 返回后至 bsd_init net_init_run 窗口 | [卡片](tasks/M1/T-M1-50.md) |
| T-M1-51 | 单变量验证 vprintf 在 OSLOG 前直接调 os_log 卡点（exp18-printf） | [卡片](tasks/M1/T-M1-51.md) |
| T-M1-52 | 16 格细分 scale_setup 与 vm_mem_bootstrap 内部窗口（exp19-vm） | [卡片](tasks/M1/T-M1-52.md) |
| T-M1-53 | POST code 白条计数器定位卡点（exp20） | [卡片](tasks/M1/T-M1-53.md) |
| T-M1-54 | 16 格 POST code 切入 vm_page_bootstrap 内部 13 个子锚点（exp21-vmpage） | [卡片](tasks/M1/T-M1-54.md) |
| T-M1-55 | 双排 POST 计数+二进制数值条定位 pmap_startup 卡点（exp22-pmapstart） | [卡片](tasks/M1/T-M1-55.md) |
| T-M1-56 | 切入 pmap_steal_memory_internal 捕获 vm_pages 偷内存卡点或 panic（exp23-steal） | [卡片](tasks/M1/T-M1-56.md) |
| T-M1-57 | pmap_enter 循环事件探针（exp24） | [卡片](tasks/M1/T-M1-57.md) |
| T-M1-58 | 正式 XNU printf/vprintf 在 OSLOG 前缓存回放补丁（core/0009） | [卡片](tasks/M1/T-M1-58.md) |
| T-M1-59 | 验证 arm_vm_init 预建 L3 窗口（exp25） | [卡片](tasks/M1/T-M1-59.md) |
| T-M1-60 | OSLOG 回调细分推进至 PE_init_iokit | [卡片](tasks/M1/T-M1-60.md) |
| T-M1-61 | 扩展 OSLOG 观测至 PE_init_iokit（exp27） | [卡片](tasks/M1/T-M1-61.md) |
| T-M1-62 | oslog_init_firehose 卡点定位 | [卡片](tasks/M1/T-M1-62.md) |
| T-M1-63 | firehose 页写测试与异常挂钩（exp29） | [卡片](tasks/M1/T-M1-63.md) |
| T-M1-64 | firehose 异常画 5 组 PC 码带（exp30） | [卡片](tasks/M1/T-M1-64.md) |
| T-M1-65 | 安全直写画异常 PC（exp31） | [卡片](tasks/M1/T-M1-65.md) |
| T-M1-66 | 正式非 PAuth 内核指令适配修复预编译 PAC 崩溃（nonpauth-macho） | [卡片](tasks/M1/T-M1-66.md) |
| T-M1-67 | clock_init后停点细分探针（exp33-postclk） | [卡片](tasks/M1/T-M1-67.md) |
| T-M1-68 | PE_init_iokit 内部细分探针（exp34-pe-iokit） | [卡片](tasks/M1/T-M1-68.md) |
| T-M1-69 | 真机验证补全 Video 参数根因修复（exp35-real-video） | [卡片](tasks/M1/T-M1-69.md) |
| T-M1-70 | panic挂钩画panic_caller定位NVR panic（exp36） | [卡片](tasks/M1/T-M1-70.md) |
| T-M1-71 | loader Video 真实参数契约落地 main | [卡片](tasks/M1/T-M1-71.md) |
| T-M1-72 | 软件 crypto_functions_t 注册 | [卡片](tasks/M1/T-M1-72.md) |
| T-M1-73 | NVRAM V3 与 16KiB top 对齐 | [卡片](tasks/M1/T-M1-73.md) |
| T-M1-74 | guard挂钩画lr定位跳转PC=0根因 | [卡片](tasks/M1/T-M1-74.md) |
| T-M1-75 | 早期 PRNG 空指针回退 | [卡片](tasks/M1/T-M1-75.md) |
| T-M1-76 | 内建 TrustCache/AMFI 运行时接口 | [卡片](tasks/M1/T-M1-76.md) |
| T-M1-77 | 内建平台专家 personality | [卡片](tasks/M1/T-M1-77.md) |
| T-M1-78 | guard布PE_lockdown与平台专家start探针 | [卡片](tasks/M1/T-M1-78.md) |
| T-M1-79 | SM8150 GICv3 Group1NS虚拟定时器INTID19接线 | [卡片](tasks/M1/T-M1-79.md) |
| T-M1-80 | guard集成T-M1-79定时器路由并画中断计数 | [卡片](tasks/M1/T-M1-80.md) |
| T-M1-81 | 原生cpus=1注册bootCPU并唤醒ml_set_max_cpus | [卡片](tasks/M1/T-M1-81.md) |
| T-M1-PRE-01 | 设备只读基线与 `device.lock.toml` 补全 | [卡片](tasks/M1/T-M1-PRE-01.md) |
| T-M1-PRE-02 | physmap 对齐越界风险主机模型 | [卡片](tasks/M1/T-M1-PRE-02.md) |
| T-M1-PRE-03 | 早期日志盲区主机取证与最小出口方案 | [卡片](tasks/M1/T-M1-PRE-03.md) |
| T-M1-PRE-04 | GICv3 与 ARM 架构定时器路由主机取证及最小接线方案 | [卡片](tasks/M1/T-M1-PRE-04.md) |
| T-M1-PRE-05 | PSCI 8 核启动与 XNU SMP 入口衔接主机取证及方案 | [卡片](tasks/M1/T-M1-PRE-05.md) |
| T-M1-PRE-06 | UFS 根挂载上电时钟/GDSC/复位序列主机取证与模型 | [卡片](tasks/M1/T-M1-PRE-06.md) |
| T-M1-PRE-07 | `arm_vm_init` MMU/physmap/PTOV 后段几何与前置条件主机模型 | [卡片](tasks/M1/T-M1-PRE-07.md) |
| T-M1-PRE-08 | USB CDC-ECM 与 UDP 5140 内核日志通道就绪核对及模型 | [卡片](tasks/M1/T-M1-PRE-08.md) |
| T-M1-PRE-09 | `arm_vm_init` 返回后至 `raphael_kernel_bringup` 启动序列与卡点预研 | [卡片](tasks/M1/T-M1-PRE-09.md) |
| T-M1-PRE-10 | 早期页表空闲池 tt_entry_free 几何、VM_PAGE_WAIT 与可抢占性根因取证 | [卡片](tasks/M1/T-M1-PRE-10.md) |
| T-M1-PRE-11 | 跨过 pmap_startup 后至 bsd_init net_init_run 启动序列与卡点预研 | [卡片](tasks/M1/T-M1-PRE-11.md) |
| T-M1-PRE-12 | 信任缓存 img4/AMFI 接口根因接入方案预研 | [卡片](tasks/M1/T-M1-PRE-12.md) |
| T-M2-01 | Recovery 诊断载荷 ABI、payload 契约与 ADR | [卡片](tasks/M2/T-M2-01.md) |
| T-M2-02 | Recovery 最小诊断载荷构建（原 T-M1-15） | [卡片](tasks/M2/T-M2-02.md) |
| T-M2-03 | `runtime/` overlay 引擎完整化（声明式构建 + 安装/校验/回滚事务） | [卡片](tasks/M2/T-M2-03.md) |
| T-M2-04 | rootfs 最小构建链路 | [卡片](tasks/M2/T-M2-04.md) |
| T-M2-05 | `storage`：UFS/HFS+ 读写与 flush/durability 内核胶水 | [卡片](tasks/M2/T-M2-05.md) |
| T-M2-06 | `display` 可移植核心与板级事实 | [卡片](tasks/M2/T-M2-06.md) |
| T-M2-07 | `touch` GT9886 可移植核心与板级事实 | [卡片](tasks/M2/T-M2-07.md) |
| T-M2-08 | `platform` 电量计/充电（PM8150B SMB5 + FG gen4）可移植核心 | [卡片](tasks/M2/T-M2-08.md) |
| T-M2-09 | `cpu` 最小 cpufreq/DVFS（OSM 硬件 DVFS/OPP） | [卡片](tasks/M2/T-M2-09.md) |
| T-M2-10 | Userland 构建工具链 pin 与宿主构建框架 | [卡片](tasks/M2/T-M2-10.md) |
| T-M2-11 | Userland 五个基础工具实现 | [卡片](tasks/M2/T-M2-11.md) |
| T-M2-12 | Safari 修复源码构建 | [卡片](tasks/M2/T-M2-12.md) |
| T-M2-13 | 最小 runtime overlay 覆盖集 | [卡片](tasks/M2/T-M2-13.md) |
| T-M2-14 | 根卷读写与用户态最小启动 | [卡片](tasks/M2/T-M2-14.md) |
| T-M2-15 | tools/device 与 evidence 骨架 | [卡片](tasks/M2/T-M2-15.md) |
| T-M2-17 | USB ECM ifnet 桥与网络路径 | [卡片](tasks/M2/T-M2-17.md) |
| T-M2-18 | Apple IPSW rootfs 组装 | [卡片](tasks/M2/T-M2-18.md) |
| T-M2-19 | macOS CI iPhoneOS SDK 构建 | [卡片](tasks/M2/T-M2-19.md) |
| T-M2-20 | UFS CAP_64AS 与 dma_free 实施 | [卡片](tasks/M2/T-M2-20.md) |
| T-M2-21 | GT9886上电配置状态机 | [卡片](tasks/M2/T-M2-21.md) |
| T-M2-22 | PMIC按键去抖状态机 | [卡片](tasks/M2/T-M2-22.md) |
| T-M2-PRE-01 | UFS >4G DMA 与 CAP_64AS 取证提案 | [卡片](tasks/M2/T-M2-PRE-01.md) |
| T-FW-01 | 测试门禁并行化与 Schema 校验去重 | [卡片](tasks/engineering/T-FW-01.md) |
| T-FW-02 | 设备全局文件锁、worktree 私有输入共享与缓存并发锁 | [卡片](tasks/engineering/T-FW-02.md) |
| T-FW-03 | ram-boot 早期真机观测正式收编（--observe） | [卡片](tasks/engineering/T-FW-03.md) |
| T-FW-04 | 修复 tools/evidence 证据契约并接入 CI 一致性门禁 | [卡片](tasks/engineering/T-FW-04.md) |
| T-FW-05 | 任务/状态/子系统文档拆分与并行规则收口 | [卡片](tasks/engineering/T-FW-05.md) |
| T-FW-06 | 模块 CI 与 manifest 按单一 profile 构建 | [卡片](tasks/engineering/T-FW-06.md) |
| T-FW-07 | tools/fetch-inputs 支持 [turnipmetal] pin 归档拉取与哈希/大小校验 | [卡片](tasks/engineering/T-FW-07.md) |
| T-FW-08 | 受控队列执行器 queue-run（白名单 RAM 实验底座） | [卡片](tasks/engineering/T-FW-08.md) |
| T-M3-01 | SM8150 SMMU 后端纯逻辑核心（debug-only） | [卡片](tasks/M3/T-M3-01.md) |
| T-M3-02 | HCI/H4 蓝牙协议纯 C 核心库 | [卡片](tasks/M3/T-M3-02.md) |
| T-M3-03 | Adreno PM4 命令流编码核心库 | [卡片](tasks/M3/T-M3-03.md) |
| T-M3-04 | WCN3990btqca下载核心 | [卡片](tasks/M3/T-M3-04.md) |
| T-M3-05 | Adreno640 HFI协议核心 | [卡片](tasks/M3/T-M3-05.md) |
| T-M3-06 | WPA2-PSK四次握手核心 | [卡片](tasks/M3/T-M3-06.md) |
| T-M3-PRE-01 | GPU（TurnipMetal / Adreno 640）主机侧架构与调度核心预研 | [卡片](tasks/M3/T-M3-PRE-01.md) |
| T-M3-PRE-02 | iOS 18.7.8 Metal 驱动加载机制与 MTLCompiler 插件 ABI 受控静态取证 | [卡片](tasks/M3/T-M3-PRE-02.md) |
| T-M3-PRE-03 | gpu 子系统 manifest 与单环调度核心 | [卡片](tasks/M3/T-M3-PRE-03.md) |
| T-M3-PRE-05 | ArmSmmu4K 4K 页表核心引入（debug-only） | [卡片](tasks/M3/T-M3-PRE-05.md) |
| T-M3-PRE-06 | 插件 C ABI 与 Metal bundle 打包契约 | [卡片](tasks/M3/T-M3-PRE-06.md) |
| T-M3-PRE-07 | IOVA 分配器与 SMMU4K 桥接核心 | [卡片](tasks/M3/T-M3-PRE-07.md) |
