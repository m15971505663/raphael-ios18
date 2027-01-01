# T-M1-PRE-11 — 跨过 pmap_startup 后至 bsd_init net_init_run 启动序列与卡点预研

- **状态**：doing
- **依赖**：无（服务 `T-M1-16` 主线后续关卡预研；纯主机源码/二进制取证 + 模型测试）
- **证据**：待子 Agent 交付后主控验收合并入 `main` 时填写 commit、测试数与证据路径。
- **未测/遗留**：纯主机预研，非真机验证结论；后续卡点由主控在观测分支实测。
- **目标**：在 `pmap_startup`/`vm_mem_bootstrap` 修复后 XNU 将继续执行 `kernel_bootstrap` 后段与 `kernel_bootstrap_thread` 直至 `bsd_init` `net_init_run()`（USB/UDP 5140 glue 挂载点）。提前用 pinned XNU 源码（`d4514f0b`）+ RAPHAEL 编译宏事实 + `main` 补丁链取证这段路径上**实际会运行的 `STARTUP` 子系统初始化函数、外部依赖与最可能的 panic/卡点**，产出 `docs/post-pmap-startup-bootstrap-analysis.md` 与模型测试 `tests/test_post_pmap_startup_bootstrap_model.py`（只新建这 2 个文件）。

## 必须覆盖的内容（全部引用 pinned 文件+行号与 RAPHAEL 宏依据）
1. **`STARTUP` 注册表精确清单**：枚举从当前 `startup_phase`（`pmap_startup` 之后 `startup_phase` 状态：`vm_page_bootstrap` 内已调用 `STARTUP_SUB_KMEM` 与 `STARTUP_SUB_ZALLOC`）到 `STARTUP_SUB_OSLOG`、`STARTUP_SUB_MACH_IPC`、`STARTUP_SUB_SYSCTL`、`STARTUP_SUB_EARLY_BOOT`、`STARTUP_SUB_LOCKDOWN` 各阶段会实际执行的 `STARTUP`/`STARTUP_ARG` 回调（按 rank 排序，过滤掉 RAPHAEL 下 `#if` 不编译的项：参考 `docs/post-arm-vm-init-startup-analysis.md` §0.2 的宏取值——`APPLE_ARM64_ARCH_FAMILY`/`HAS_GIC_V3`/`USE_APPLEARMSMP`/`MONITOR`/`XNU_MONITOR`/`KPERF=1`/`MACH_ASSERT=0`/`RELEASE` 等，以及 `core/0001` 中 `MASTER.arm64.raphael`/`MakeInc` 配置）。指出哪些回调依赖 ADT `/chosen`/`/defaults` 属性、`stram`、`consistent-debug`、`boot-args` 或特殊机器页表状态。
2. **`kernel_bootstrap` 在 `STARTUP_SUB_OSLOG` 后至 `load_context` 之间**（`startup.c:453` 之后到 `:715`）：`console_init`、`stackshot_init`、`sched_init`、`code_signing_init`/`code_signing_configuration`（检查 ADT/内核 `cs_config` 依赖）、`PMAP_ACTIVATE_KERNEL`、`mapping_free_prime`、`machine_init`、`clock_init`/`clock_service_create`（注意 `clock_service_create` 在 `kernel_bootstrap_thread` 内）、`task_init`/`thread_init`/`workq_init`/`turnstiles_init`/`exception_init` 各自高风险依赖。
3. **AMFI / 信任缓存 / lockdown 链**（重点）：`CODESIGNING` 子系统回调、`trust_cache_runtime_init`/`load_static_trust_cache`（pinned `bsd/kern/...` 或 `osfmk/kern/...` 找到真实文件）、`OSKextRemoveKextBootstrap`、`machine_lockdown`（非 `XNU_MONITOR`/`KERNEL_INTEGRITY_KTRR`/`CTRR` 下行为）、`PE_lockdown_iokit`：在 ADT 缺 Apple 专有 trust-cache 属性或内核 prelinked 布局下是否会 `panic`？把 ADT 具体属性名和我们 `boot/adt/adtlib.py` 当前是否注入列成表。
4. **`kernel_bootstrap_thread` 至 `net_init_run()` 顺序表**：标出 `PE_init_iokit()`、`spllo()`（开中断——GIC 未初始化下哪些中断可能立即进来，参考 `docs/gic-timer-route-analysis.md`）、`initialize_screen`、`vm_commpage`、trust cache、`bsd_init` 内各步骤直到 `net_init_run()` 的精确调用顺序，并推荐 **16 个观测检查点锚点清单**（按执行顺序给出具体源文件、函数名、上下文语句锚点，供主控下一轮 guard 色带/POST 计数直接套用）以及若 USB/UDP 起来前 `bsd_init` 内可能卡住的 5 个点。
5. 模型测试：用纯标准库 Python 模型表示阶段顺序与门控条件（RAPHAEL 宏开关 vs 启用），断言关键回调只在对应宏开启时执行、`code=...` 推荐锚点顺序与 `kernel_bootstrap`/`kernel_bootstrap_thread` 真实调用顺序一致（测试读取补丁文件 `kernel/patches/...` 断言锚点上下文确实存在于本分支补丁链，注意本卡基于 `main` 无 guard `0007` 色带，锚点应针对 pinned 源码与 `main` 现有补丁上下文），含至少 2 个变异负例测试。文本不得含 `/Users` 或 `/home/zengfan`。

## 范围与纪律
- 工作位置：专属 worktree `/home/zengfan/文档/默认项目/k20pro/worktrees/T-M1-PRE-11`（分支 `feat/T-M1-PRE-11`，基于本地 `main`）。只新建 `docs/post-pmap-startup-bootstrap-analysis.md` 和 `tests/test_post_pmap_startup_bootstrap_model.py` 两个文件。
- pinned XNU bare 仓可只读使用 `/tmp/xnu-cache-T-M1-43/xnu.git`（`git --git-dir=... show/grep`，严禁写入）；如不存在用 `tools/xnu-tree sync /tmp/...` 到私有 `/tmp` 目录（不碰共享缓存写操作）。可参考 `docs/post-arm-vm-init-startup-analysis.md`、`docs/gic-timer-route-analysis.md`、`docs/early-console-options-analysis.md`、`docs/usb-ecm-udp-log-readiness.md`（只读，不修改）。
- 不改任务卡状态/`TASKS.md`/`STATUS.md`/`test_tasks_board.py`；授权普通 push `origin feat/T-M1-PRE-11` 跑 `host.yml` CI；不碰手机/队列/其它 worktree。
- 本地 `./tools/check` 全绿后提交（commit subject `docs: analyze post-pmap-startup bootstrap sequence` ≤80 字符，显式 `git add` 2 个新文件）并普通 push。证据写 `<worktree>/artifacts/pre11-post-pmap/`（gitignored），保留 worktree 供主控验收合并。
