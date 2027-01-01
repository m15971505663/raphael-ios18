# T-M1-PRE-08 — USB CDC-ECM 与 UDP 5140 内核日志通道就绪核对及模型

- **状态**：done
- **依赖**：无（纯主机只读源码取证与状态模型，服务 `T-M1-16` M1 Gate 的 USB/UDP 内核日志硬指标与后续内核日志可见性）
- **证据**：实现提交 `96e3e2949e4a2c51699b7c555e37c5c69ce7026f`（分支 `feat/T-M1-PRE-08`，kimi-k3.2-flash 子 Agent 本地提交未 push），经主控 `--no-ff` 合并入本地 `main`（merge commit `81399fbb613ebd017ffbf0e955e4f7692aa94366`）。严格 2 个新增文件（`docs/usb-ecm-udp-log-readiness.md`、`tests/test_usb_ecm_udp_readiness_model.py`），既有文件零改动。主控独立复核：白名单精确、抽查 `core/0004` `net_init_run()` 后 USB 钩子与 `xnu_read_mac_property`（6 字节单播二进制 MAC）源码属实、在 worktree 独立重跑 `./tools/check`（1049 tests / 82 modules 全绿）与模型测试 15 个全过（含 3 个变异负例与 30+ 源码锚点核对）；合并后干净 `main` 上 `./tools/check` 全绿，`evidence --check` 无新增 warning（基线 2 条）。核心结论：M1 日志走自研 `raphael_kernel_log`→`glue_log_emit`→`sm8150_usb_log_build_frame` 裸 Ethernet/IPv4/UDP（`192.168.7.2:5140`）bulk IN 帧，不经 BSD socket/不挂钩 `kprintf`；唯一启动入口 `raphael_kernel_usb_start` 由 `core/0004` 挂在 `bsd_init` 的 `net_init_run()` 后，故当前 `arm_vm_init` 阶段必然 `udp_packets=0`；泵线程 1ms 轮询 `GEVNTCOUNT` 不依赖 GIC SPI 133；`adtlib` 注入的 6 字节 MAC 与 XNU 读取端格式字节级一致但需显式 `usb_mac_from_lock` 生成注入。证据 `调试记录/2027-01-01-usb-ecm-udp-log-readiness/`。
- **未测/遗留**：纯主机预研卡，提案未落代码/补丁/`board.toml`/manifest（`usb/manifest.toml` 关于 MAC 配置与“`limits`”表述刷新留后续实施卡）；PHY rails（`phy_power=NULL`）是否由 ABL 保持供电、`clock-rpmh` 在 bringup 前的 init 状态、宿主机 `192.168.7.1/24` 与对端 MAC 预配、`kprintf`/`panic` 是否桥接进 `raphael_kernel_log`（当前 `glue_log_emit` 非 panic-safe）均为 open-item；未真机验证 USB 枚举或 UDP 5140 收包；未 push `main`。
- **目标**：对照 `kernel/subsystems/usb/manifest.toml` 的 `limits`/`next_action`、本仓 USB 驱动/glue、ADT MAC 属性注入与 XNU `core/0004` 等补丁，核实 M1 阶段让内核日志通过 USB CDC-ECM + UDP 5140 发出的真实前置条件（PHY rails/GDSC、MAC 属性读取、设备枚举、GIC 未就绪时的 polled 模式、`bsd_init` 启动时机与早期串口/屏幕替代关系），给出最小单变量验证路径提案文本与双实现就绪模型。**本卡不改任何驱动源码/补丁/配置。**

## 一句话边界（硬约束）
只允许**新建** 2 个文件（`A` 状态）：`docs/usb-ecm-udp-log-readiness.md` 与 `tests/test_usb_ecm_udp_readiness_model.py`；**既有文件零修改、零删除**。不运行 `tools/xnu-tree`，不触碰手机/`tools/device`/`fastboot`/`adb` 或 `/tmp/raphael-device-queue`，不读取仓库外私有 MAC/序列号文件（测试一律使用合成合法单播 MAC 常量），不合并 `main`、**不 push**（仅本地 commit 到 `feat/T-M1-PRE-08`）。

## 取证入口与文本红线
- 本仓只读源码与配置：
  - `kernel/subsystems/usb/manifest.toml`（完整列出 `limits`、`next_action` 与声明的 `source`/`host_tests`/profile 配置）；
  - USB 驱动与 glue 源码目录（先用 Glob/Grep 在 `drivers/` 下定位 USB device/CDC-ECM 相关模块目录，例如 `drivers/soc/sm8150/usb*` 或类似目录，以及 `kernel/subsystems/usb/` 下文件，以实际仓库路径为准并写精确相对路径+行号）；
  - XNU 补丁 `/home/zengfan/文档/默认项目/k20pro/raphael-ios18/kernel/patches/xnu-11215.81.4/core/`（尤其 `core/0004` 若与 USB 早期启动相关，以及涉及 `bsd_init`/`IOKit`/`console`/`udp`/`kprintf`/`debug` boot-arg 的补丁，先 grep 定位真实补丁文件名与行号，不要凭编号臆测 `core/0004` 内容——先读它的 subject 与 diff）；
  - `boot/adt/adtlib.py`（约 `:645-665` 与 `_validate_runtime_mac` 附近已有 `raphael-usb-mac`/`raphael-usb-peer-mac` 注入逻辑——核对它写入的是几字节什么格式的值、由哪个函数调用、`integrate.py` 什么时候触发）与 `drivers` 内 XNU glue 读取这两个属性名的代码是否字节级一致；
  - `boards/raphael/board.toml` 与 `boards/profiles/*.toml`（只读，找 USB/UDP/日志/boot-arg 相关键与值，如 `debug`/`kprintf`/`usb` 相关 token，引用行号）；
  - pinned XNU bare 只读 `git --git-dir=/home/zengfan/文档/默认项目/k20pro/raphael-ios18/research/xnu/xnu.git show d4514f0bc1d3f944c22d92e68b646ac3fb40d452:<path>`（核对 XNU 网络栈/`if_ether`/`udp`/`kprintf` 或 AppleUSB 日志通道 hook 点的真实接口，若本仓是用自研网络/UDP glue 而非完整 BSD socket 栈，必须按本仓真实实现说明）。
- **文本格式红线**：git 跟踪文本严禁含 `/home/`、`/Users/`（命令示例用 `<repo>`/`<xnu-bare>` 占位）、废弃旧仓全名（`UniXNU-raphael-iOS18-K20Pro`、`UniXNU-raphael-next`）；**严禁把任何真实设备 MAC/序列号写进报告或测试**，测试只用文档保留示例 MAC（如 `02:00:00:00:00:01` 这类本地单播合成地址）。引用源码路径写相对路径 `<path>:<行号>`。Python 首行 SPDX/docstring。新文件先 `git add` 再跑 `./tools/check`。

## 必须回答的取证问题（逐条给文件+行号，无证据标 open-item）
1. **USB 日志通道架构真相**：本仓 M1 宣称的“USB/UDP 日志”走的是哪条代码路径——是 XNU 原生 BSD socket/UDP 栈 + USB 网卡接口，还是自研裸 UDP/IPv4/ICMP 或 USB ECM 帧封装模块？内核日志从哪个 hook（`kprintf` 回调、`PE_putc`、`console_write_char`、`core/0005`/其它补丁 hook 或 `raphael_kernel_bringup` 内显式调用）进入该通道？给出精确调用链与函数名/行号。
2. **启动时机与 `core/0004` 等补丁核对**：USB 控制器/ECM 在哪一阶段被初始化（`bsd_init` 内、`arm_init` 某点、还是 `raphael_kernel_bringup` 内）？`arm_vm_init` 之前/刚返回时是否已可用？若内核在 `bsd_init` 之前 panic（如当前 `arm_vm_init` 阶段），USB/UDP 日志是否**根本还没启动**（这直接解释为什么最近几次真机 `udp_packets=0`、`usb_ecm_seen=false`——明确用代码证据回答这一点）？
3. **PHY/时钟/GDSC/MAC 与 GIC 依赖清单**：
   - 对照 `boards/raphael/board.toml` 与 USB 驱动源码盘点 USB 控制器基址、PHY 基址、时钟 vote（含 `ref_aux`/核心时钟等实际在代码里的 vote 项）、GDSC 上电检查、PHY reset 与 link 状态轮询是否已实现；逐项标明已实现并已在默认路径调用 vs 未实现/未调用。
   - 核对 `raphael-usb-mac`/`raphael-usb-peer-mac` 在 `adtlib.py` 中的值格式（是否 6 字节原始字节还是字符串、长度与占位标志）与 XNU 侧读取代码期望格式是否完全匹配；检查 USB 驱动是否从 ADT `/chosen` 读取它们、读取失败时的行为（返回错误或 fallback？给出精确行为）。
   - 中断 vs 轮询：USB 控制器事件/DMA 完成与 UDP 收包当前是否依赖 GIC 中断（对照 `T-M1-PRE-04` GIC 结论：M1 早期 `pe_fiq`/`gPicBase` 在 RAPHAEL 下未就绪）；若驱动支持 polled 模式，指出开启条件/函数参数；若写死依赖 IRQ，明确列为缺口。
4. **最小验证路径提案（仅文本）**：
   - 给出按 M1 主线窗口推进的单变量验证顺序建议：例如先在 RAM 启动跨过 `arm_vm_init` 后确认 USB 初始化入口是否被触达（可复用现有 `core/0007` 色带空位做纯观测点建议，但本卡不写代码），再观测 USB 设备枚举（`usb_new_ids`）→ ECM 接口出现 → UDP 5140 首包；明确每个阶段在宿主机 `tools/device`/`ram-boot` 结果 JSON（`usb_new_ids`、`usb_ecm_seen`、`udp_packets` 等字段）里的可观测判据（只引用仓库内 `tools/` 代码中这些字段的真实定义行号，不运行它们）。
   - 同步指出 `usb/manifest.toml` `limits`/`next_action` 中哪些描述已过期或与代码现状不符（列出原文位置与建议新表述文本，但本卡不改 manifest）。

## 模型测试 `tests/test_usb_ecm_udp_readiness_model.py`（纯标准库 unittest，离线 <5 秒）
- 顶部常量注明来源（USB 端点/描述符类型或状态码、UDP 端口号 5140、MAC 长度 6、超时或状态位来源文件行号；MAC 全用合成常量）。
- **双实现互验**：构建 USB CDC-ECM + UDP 日志通道就绪状态机（阶段节点：PHY/GDSC 电源就绪 → 控制器核心时钟 vote → MAC 属性有效 → USB 控制器复位/枚举使能 → host 端枚举 ECM → ECM link up → 日志 hook 已注册且目标就绪 → UDP 帧可发送）：一套用**依赖闭式判定器**（给定已完成集合与失败集合，判定每个阶段能否进入、整链是否就绪），另一套用**逐步事件回放模拟器**（按事件流推进内部状态，模拟枚举失败/MAC 属性缺失/GIC IRQ 阻塞超时等）互相对拍，在数十组合法顺序、乱序、缺失前置与单点失败场景下断言结论完全一致。
- **源码契约静态核对**：测试用 `Path(__file__).resolve().parents[1]` 读取仓库内真实源码文本（`adtlib.py`、定位到的 USB XNU glue 源码、`core/0004` 等相关补丁文本），断言报告给出的 ≥4 个关键属性名/函数名/启动调用锚点在当前仓库代码中真实存在（若某项源码核对失败应让测试真实失败，不许写永真绕过）。
- **≥3 个模型变异负例**：用 `assertNotEqual`/`assertRaises` 在固定受影响场景抓差异（例如：① 把 MAC 属性校验从 6 字节二进制放宽成任意长度字符串仍判就绪；② 忽略 GIC/IRQ 未就绪约束在 polled 未开启时仍判事件可完成；③ 把日志 hook 就绪提前到 USB 控制器初始化之前仍判链路 ready）。运行 <5 秒，不读 `/tmp`、网络或仓库外私有文件。

## 验证、证据与交付
- 新文件先 `git add` 再跑干净系统环境（不传 `dangerouslyDisableSandbox=true`）：
  `env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/home/zengfan TMPDIR=/tmp LANG=C.UTF-8 LC_ALL=C.UTF-8 ./tools/check` 全绿（基线 1034 tests / 81 modules 之上加本卡新增模块与测试）；同环境跑 `python3 -m unittest -v tests.test_usb_ecm_udp_readiness_model`、`python3 tools/tasks validate --check-board` 与主仓 `python3 tools/evidence --check`（先 `--help` 确认 `--evidence-dir` 语义后校验本卡目录无新增 warning，基线 2 条）。
- 证据归档 `/home/zengfan/文档/默认项目/k20pro/调试记录/2027-01-01-usb-ecm-udp-log-readiness/`（`README.md`、`结论.md`、脱敏 `commands.txt`、`logs/` 测试输出与关键源码摘录；若写 `evidence.json`：`date="2027-01-01"`、`topic="usb-ecm-udp-log-readiness"`、无 `/home/` 与无私有 MAC）。提交前 `git status --porcelain` 干净。
- 本地 commit（message `docs: analyze USB ECM and UDP 5140 log readiness` ≤80 字符），**不 push、不合并 main**。绝不改任务卡状态行、`TASKS.md`、`STATUS.md`、`tests/test_tasks_board.py`。只在指定 worktree（`/home/zengfan/文档/默认项目/k20pro/worktrees/T-M1-PRE-08`，分支 `feat/T-M1-PRE-08`）工作，每次 Bash 先 `cd` 自检，Read/Write 用绝对路径。

## 最终返回报告格式
```text
任务：T-M1-PRE-08
结果：完成 / 阻塞 / 失败
提交：<commit sha 与分支 feat/T-M1-PRE-08>
验证：<模型测试数与变异负例、./tools/check 测试数与模块数、validate/evidence 结果>
证据/产物：<2 个新建文件路径、证据目录路径、USB/UDP 日志真实代码路径与启动阶段一句话、为何当前实验 udp_packets=0 的代码级解释、MAC 属性格式核对结论>
未测/遗留：<未落代码/未真机 USB 验证、open-item 清单>
```
