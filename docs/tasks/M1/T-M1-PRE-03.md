# T-M1-PRE-03 — PRE-MORTEM B3/E2 早期日志盲区的主机只读取证与最小日志出口方案（不改代码）

- **状态**：done
- **依赖**：无（纯主机只读源码/补丁取证与几何模型；在 M1 `T-M1-16` retry-10 真机运行期间并行预研，不修改任何 XNU 补丁、驱动代码、`board.toml` 或 `daily`/`recovery` 配置）
- **证据**：实现提交 `246050aed16851d7d9b32b1c6f4f4a8c5c7d77fe` 经主控 `--no-ff` 合并入 `main`（恰好 2 个新文件 `docs/early-console-options-analysis.md` 与 `tests/test_early_console_model.py`，既有文件零改动）。主控独立复核：三点 diff 白名单与 `git status` 干净、无 `/home/` 敏感串；抽查 pinned XNU `arm_vm_init.c:2178-2193`（`set_mmu_ttb_alternate(cpu_ttep)` 后 `set_mmu_ttb(invalid_ttep)`）、`pe_init.c:130-142`（`pram` 缺失即返回）与 `raphael_early_stage.c:519-530` 行号真实一致；独立复跑 `tests.test_early_console_model` 14 项全过（含双实现互验与 4 个变异负例）与 `evidence --check`（无新增 warning）；worktree 与合并后 `main` 上 `./tools/check` 均全绿（919 tests across 72 modules）。证据归档 `调试记录/2026-12-31-early-console-options/`。
- **未测/遗留**：结论：`0x9c000000` 在 `arm_init` 入口蓝标点（`arm_vm_init` 前）可用低恒等 VA（Write-Back 需 `dc civac`），`arm_vm_init` 末尾 TTBR0 切为 `invalid_ttep` 后低 VA 失效、须用 `ml_io_map()` 非缓存 IO view（现有 bringup 已是该路径）；本机无已证实空闲调试 UART（`0xa90000` 为 WCN3990 蓝牙 HCI 口，`0xc8c000` 4 线口引脚/电平未证且 GENI 时钟前置不具备）；XNU paniclog 因 ADT 无 `/pram` 使 `gPanicBase=0`、`debug_buf_size=0` 不落缓冲；推荐方案 A（常开屏幕早期文本日志栏：蓝标前低 VA+缓存清理、之后 `ml_io_map` view）仅为提案未实施。未测真机写屏、warm-reset DRAM 保留与回读；`fastboot fetch` 红线不变；未接触真机。
- **目标**：针对 `docs/PRE-MORTEM.md` B3/E2（`arm_init` 蓝标后到 `bsd_init` `net_init_run()` 启动 USB ECM/UDP 5140 之间没有内核日志输出，若 retry-10 越过蓝标后 panic/挂死只能看到屏幕色块或黑屏）做严格的主机只读取证：查清三条候选早期日志出口（A. 复用现有早显 framebuffer 映射/机制输出最小文本环或 panic 摘要；B. SM8150 MMIO 轮询 UART TX；C. 保留 DRAM 环形日志区 + 失败后回读）在当前 pinned 源码与本机硬件事实下的真实前置条件（尤其是 **MMU 页表映射是否覆盖 `0x9c000000`**、UART 时钟/供电/pinctrl 依赖、warm-reset DRAM 保留与回读通道是否成立），给出带精确源码/行号引用的方案对比、open-item 清单与一个最小下一步单变量提案文本（**只写提案，不改代码**），并用模型测试验证屏幕日志几何与环形缓冲边界数学。
- **范围**：**只允许新建 2 个文件**（`A`）：`docs/early-console-options-analysis.md` 与 `tests/test_early_console_model.py`；**既有文件零修改**。
- **非目标**：不改 `kernel/patches/`、不改 `drivers/`、不改 `boards/raphael/board.toml`、不新增 boot-arg/NVRAM key、不实现 UART/屏幕日志代码、不接触真机。

## 已核实的事实与本机取证入口（主控已在 `main` 核对）

1. **盲区与早显基础事实**：
   - `docs/PRE-MORTEM.md` 第 49 行（B3）、86–87 行（E1/E2）、97 行（F2）：阶段色与 12×20 故障页来自 `drivers/common/early-stage` + `boot/device` + `core/0001`；retry-7 浅绿、retry-8/9 玫瑰已真机摄像头验证；`XNU` 自身的异常/panic 不使用 boot chain 的 VBOR 故障页；M1-30 USB/CDC-ECM 日志在 `core/0004` 前移到 `bsd_init` `net_init_run()` 后（PRE-MORTEM 标 `pinned bsd_init.c:873-878,880-913`，你自己核对 `core/0004` patch 与 pin 源码行号）。
   - `boards/raphael/board.toml` `[display]`（约 `:221-238`）与 `drivers/common/early-stage/include/raphael_early_stage_facts.h`（约 `:28-50`）已来源化的 ABL continuous-splash framebuffer 常量：
     - `early_fb_base = "0x9c000000"`（`RAPHAEL_EARLY_FB_BASE`）、保留大小 `0x02400000`（36 MiB，`early_fb_size`）、active frame `stride*height = 4320*2340 = 10,108,800 = 0x9A3F80`（`RAPHAEL_EARLY_FB_FRAME_BYTES`）；
     - 宽 `1080`、高 `2340`、`bpp=32`、`stride=4320` 字节、`early_fb_pixel_format = "bgrx8888"`（小端 `0xAARRGGBB`、内存字节 `[B,G,R,X]`，T-M1-33 已真机纠正颜色序）；
     - `RAPHAEL_EARLY_FB_FAILURE_BAND_ROWS = 128`（前 128 行已用于 failure band——你提出的屏幕日志区域几何必须明确避开既有 failure band/阶段色区域，或说明覆盖关系是否安全）。
   - `drivers/common/early-stage/include/raphael_early_stage.h`（约 `:35`、`:135-165` 及后续）：现有故障页为 `12` 列 × `20` 行网格（`RAPHAEL_EARLY_FAULT_GRID_COLS/ROWS` 等常量，含 `GRID_X` 等——**自己读该头文件和对应 `src/*.c` 把现有 cell 宽高像素、颜色字面值和位编码方式读出来**，方案里若复用该网格/字体常量直接引用这些已来源化常量，不要另造无出处的字体宽度/高度数字）。
   - 现有阶段色实现位置：grep `RAPHAEL_EARLY_STAGE` / `XNU_START_ENTRY` / `arm_init` / `0x9c` 在 `drivers/common/early-stage/src/`、`boot/device/`、`kernel/patches/xnu-11215.81.4/core/` 与 `kernel/patches/` 全目录，弄清：
     - `start.s` 玫瑰 `XNU_START_ENTRY` 是谁写的（`T-M1-35` 改用了开源 `start.s` 入口 stub/补丁——找到本仓 `kernel/patches/` 或外部模块源码里写玫瑰/蓝标的**真实文件与函数名**）；
     - **`arm_init` 蓝标具体由哪段代码写的**（`core/0001` patch 还是别的补丁/模块？逐行读它的写屏代码：用的是什么虚拟地址/物理地址转换函数（`phystokv`？固定 VA？`ml_io_map`？直接物理地址？）、写屏幕时 MMU/页表处于什么状态、写多少字节/什么颜色值）。这是判断“蓝标之后屏幕还能不能继续写”的**最直接代码证据**！
   - 先 grep `kernel/patches/xnu-11215.81.4/` 所有补丁里对 `arm_init.c`、`arm_vm_init.c`、`bsd_init.c`、`start.s`、异常向量/串口相关的修改，确认现有补丁已经改了哪些早期观测点、哪些没改（不要只看上游 pin 忽略本仓补丁！）。

2. **pinned XNU 源码只读取证（禁止写 bare 仓、禁止 `tools/xnu-tree`）**：
   - `pins/xnu.toml [xnu]` commit `d4514f0bc1d3f944c22d92e68b646ac3fb40d452`（执行时读文件核对）。
   - bare git 绝对路径（worktree 内无此目录，用主仓绝对路径**只读**）：`/home/zengfan/文档/默认项目/k20pro/raphael-ios18/research/xnu/xnu.git`，命令形如 `git --git-dir=<路径> show <commit>:osfmk/arm64/arm_vm_init.c` 与 `git --git-dir=<路径> grep -n <pattern> <commit> -- osfmk pexpert`（纯只读，不 checkout/fetch/gc，不动 `.lock`）。
   - 必须回答（每条给 pinned 文件+行号+简短原文）：
     a) **`0x9c000000` 的虚拟地址映射状态时间线**：从开源 `start.s` 开启 MMU 建立 bootstrap 映射（读 pinned `osfmk/arm64/start.s` 中 bootstrap L1/L2 表怎么映射物理内存、`kernel_text_vmaddr`/`kernel_base`/`memory_map` 窗口覆盖哪些 PA 范围），到 `arm_vm_init`（`physmap_base`/`phystokv` 何时可用、`arm_vm_init.c` 在 `physmap` 建立前后对非内核静态区物理地址怎么 `phystokv`/`ml_io_map`），再到 `arm_init` 蓝标点与后续 `PE_init`/`bsd_init` 前：判断 `0x9c000000` 在这些点上**分别有没有已建立的可用虚拟地址映射**（特别是 `core/0001` 蓝标写屏用的 VA 是怎么得到的、能直接复用到整个 `arm_init` 区间吗）。如果某点没有映射，给出 pinned 源码里正确的早期映射 API（含签名与调用前提行号）或指出限制。
     b) **XNU 早期 panic/异常路径**：grep `panic`、`panic_log`、`paniclog`、`kdp`、`Debugger`、`PE_call_trap`、`panic_trap`、`unresolved_kernel_trap`、`data_abort` 等在 `osfmk/kern/debug.c`、`osfmk/arm64/`、`pexpert/arm/`（以及本仓补丁对它们的修改）：当 `bsd_init` 前发生 `panic()` 或未处理数据异常时，XNU 会把 panic 字符串写到哪个缓冲区（找真实全局变量/缓冲区符号名、它位于内核静态区还是固定物理区、何时被清零/拷贝到持久区——grep `panic_log` / `saved_panic` 等）、会不会尝试串口/`printf`（`console` 未初始化时走什么函数）、最后是自旋、重启还是掉电（`platform` 重启钩子）。这解释了为什么蓝标后 panic 在屏幕上没有额外提示，并决定“Hook/读取该缓冲区”是否可行。
     c) 当前 `kernel-log` ring 与 UDP 5140 sink 在代码里的位置（grep `kernel-log` / `udp` / `5140` 在 `drivers/` 与 `kernel/patches/`），确认它在 `net_init_run` 前日志确实是“进内存 ring 但无人发送”还是“直接丢弃”（读源码确认 ring 缓冲在哪、容量多少、重启后是否还在——这直接影响方案 C 是否需要另造 ring）。

3. **UART 候选取证（pinned Linux/DTS，下载 raw 到 `/tmp` 本卡专用临时目录，完成后清理，不提交源码）**：
   - `pins/linux-reference.toml` 两个 pin：
     - `[mainline]`：`torvalds/linux` commit `adc218676eef25575469234709c2d87185ca223a`（v6.12）。raw URL 模板 `https://raw.githubusercontent.com/torvalds/linux/adc218676eef25575469234709c2d87185ca223a/<path>`。先下载 `arch/arm64/boot/dts/qcom/sm8150.dtsi`（在 `mainline.paths` 里），看它是否 `include "sm8150-qupv3.dtsi"` 或内联 `uart@`/`serial@`/`qcom,geni-uart` 节点；若引用 `sm8150-qupv3.dtsi` 而 `mainline.paths` 没列它，也可按同一 commit raw URL 下载该文件用于取证（但报告里写纯 `<path>:<line>`，**不要写 `linux:mainline:arch/arm64/boot/dts/qcom/sm8150-qupv3.dtsi` 这种 `linux:mainline:` 前缀引用格式**——`tools/check` 对 `linux:mainline:<path>` 字符串会强制要求 `path` 在 `pins/linux-reference.toml` 列表内！所有路径都统一写纯文本 `path:line` 格式最稳妥）。
     - `[raphael-dts]`：`LineageOS/android_kernel_xiaomi_sm8150` commit `59220a048d04516e7fe1dfc094507930166a1e60`，raw URL `https://raw.githubusercontent.com/LineageOS/android_kernel_xiaomi_sm8150/59220a048d04516e7fe1dfc094507930166a1e60/<path>`。下载并检查：`arch/arm64/boot/dts/qcom/sm8150-qupv3.dtsi`、`arch/arm64/boot/dts/qcom/xiaomi/overlay/raphael/raphael-sm8150.dtsi`、`arch/arm64/boot/dts/qcom/xiaomi/overlay/common/xiaomi-sm8150-common.dtsi`（均见 `pins/linux-reference.toml [raphael-dts].paths`），grep 所有 `serial@`、`uart`、相关 `&serial`/`&uart` 引用与 `status`、pinctrl、`clocks`（`GCC_QUPV3_WRAP*_S*_CLK` 等）与 `current-speed`。
   - **必须明确指出**：`boards/raphael/board.toml` `[bluetooth]` 里的 `uart_base = "0xa90000"`（`bus = "qupv3_se12_2uart"`、`GCC_QUPV3_WRAP1_S4_CLK`、DTS 来源 `sm8150-qupv3.dtsi:418-432`）**是 WCN3990 蓝牙 HCI 串口**，不是已证可用的空闲调试串口；把调试日志往这个 UART 写会不会打到蓝牙芯片 RX、WCN3990 未上电/时钟未开时写寄存器是否总线挂起，都要分析并标风险。在 DTS 里列出 raphael 其它候选 `serial@<base>`（如有），逐个给出 `reg` 基地址、`compatible`、DTS `status`、clock/pinctrl 来源行号；如果 raphael overlay 没有启用任何空闲 debug UART（或蓝牙口是唯一 enabled 口），如实给出“本机无现成无冲突调试 UART 证据”的判决！
   - GENI UART TX 前置条件（下载 pinned mainline 同 commit 的 `drivers/tty/serial/qcom_geni_serial.c` 和 `drivers/soc/qcom/qcom-geni-se.c` 到 `/tmp` 临时目录；若 404 用 `curl -s -o /dev/null -w "%{http_code}"` 探测 v6.12 正确路径）：列出在完全未初始化或仅 bootloader 部分初始化的 QUPv3 SE 上直接 MMIO 写 TX FIFO 需要哪些寄存器/状态条件（如 `GENI_CGC_CTRL` 时钟门控、`GENI_TX_FIFOn` 偏移、UART 模式配置、`SE_CLK` 使能与频率来源、波特率除数依赖 `s_clk` 频率）。区分“bootloader 已初始化串口且时钟未关”（**本机未证实，标 open-item**）与“内核自己初始化时钟/串口”（需要 GCC/QUP 时钟驱动，M1 早期不具备）两种情况的真实难度。

4. **方案 C（DRAM 保留环/持久 panic 区 + 失败后回读）的硬件闭环证伪/证明**：
   - 分析要成立必须同时满足：① 写入的物理区在目标时刻有可用映射且不与 XNU 自用内存冲突（或已在 `board.toml`/boot 链保留）；② 失败后重启（warm reset 还是 cold reset？长按电源+音量下进 fastboot 属于哪种复位、PMIC/PSCI 路径）期间 **ABL/XBL 与 DDR 初始化是否保留 DRAM 原内容**（查 pinned Linux `sm8150.dtsi` 或 `board.toml` 有没有 `reserved-memory` 节点/`ramoops`/`pstore`/`cont_splash_region` 等保留区定义可借鉴；查 `pins/linux-reference.toml` 内已 pin 的 DTS 文件里 `reserved-memory` / `cont_splash` 段落行号！注意 `0x9c000000` 的 `cont_splash_region` 本身就是 bootloader 保留内存的证据之一——读 DTS `reserved-memory` 看还有哪些保留区）；③ 重启进 fastboot 后**有没有已验证可读的回读通道**（小米 locked ABL fastboot 是否支持任意内存读取——查本仓 `tools/device` 或既有文档/命令记录里 fastboot 可用命令证据；不要假设 `fastboot fetch` 可用，PRE-MORTEM 或 `T-M1-16` 红线提过不执行 `oem lock`/`fetch`；若回读需要二次 RAM 启动一个读屏/导出的 payload 或进已有系统读 `/dev/mem`，分析二次启动时 ABL 是否会先覆写该区域）。
   - 诚实区分“源码/DTS 已证实事实”与“真机硬件行为 open-item（如 warm boot DDR 保留率、ABL 内存擦除范围、fastboot 内存读取支持）”，绝不编造“RAM 重启一定不丢”。

## 报告 `docs/early-console-options-analysis.md` 必须产出的结论

1. **三方案对比表**（维度至少含：MMU 映射前置是否满足及证据、时钟/供电/pinctrl 前置、输出可观测通道（摄像头拍屏已有 `ffmpeg /dev/video0` 成熟证据 vs UART 需外接 USB-TTL 且线序/电平未证实 vs 内存回读通道）、对 `core` 补丁/`daily` 基线的侵入面、失败可靠性（panic 自旋前能否保证写完）、主要 open-item），每个结论带精确来源。
2. **明确单一推荐的最小下一步方案**（只写提案，不实现）：
   - 假设你推荐方案 A（或基于证据更优的其它方案——由证据决定，不预设答案）：给出提案要修改的**精确文件与函数**（如 `core/0001` 中现有蓝标写屏函数附近或 `drivers/common/early-stage` 内新增内部接口——注意若改 `core/0001` 补丁须说明须经 `tools/xnu-tree` 在 pin 树上改原提交重新 `export` 而不是手编行号 patch，遵守 AGENTS §5）、内存映射依据（直接复用蓝标已验证可用的 VA 还是需 `phystokv`）、具体几何布局（避开 failure band 与现有色标冲突的矩形区域、复用 `early-stage` 已有 cell 像素尺寸常量算出的行列数、每行字节偏移 `row * RAPHAEL_EARLY_FB_STRIDE_BYTES` 与像素 BGRX 字格式）、显示内容策略（纯 ASCII 固定 16 进制/字符子集 or 直接转发 kernel-log ring 最近 N 行，且**不新增 `daily` boot-arg、不加默认诊断开关**——硬规则 3；如做成正式功能须说明它作为唯一早期日志出口的行为而非临时开关，或明确仅作后续单变量实验候选）、以及改动如何只在后续独立立卡实施且验证分层（L0→L3→L4→L5 RAM）。
   - 对 retry-10 当前的意义：说明 retry-10 本身**不改镜像、不换方案**（retry-10 继续用固定 sha256 镜像做单次验证），本提案只在 retry-10 结果显示“过蓝后卡住/无蓝也无 UDP”时，为下一次单变量实验提供有源码依据的方向，避免主控盲目猜原因。
3. git 跟踪文本零 `/home/`、零 `/Users/`、零废弃旧仓全名（`UniXNU-raphael-iOS18-K20Pro`、`UniXNU-raphael-next`）；引用源码路径用纯文本相对路径+行号；`linux:mainline:<path>` 形式只在 `path` 确认列于 `pins/linux-reference.toml [mainline].paths` 时才可使用（建议统一纯文本 `path:line`）。

## Python 模型测试 `tests/test_early_console_model.py`（只允许新建这一个代码文件）

- 纯 Python 标准库 `unittest`，首行模块 docstring 写明能抓到的缺陷类别，顶部以命名常量写出建模用到的全部数值并逐行注释精确来源（如 `RAPHAEL_EARLY_FB_BASE`/`STRIDE`/`WIDTH`/`HEIGHT`/`BPP`/`FRAME_BYTES`/`FAILURE_BAND_ROWS`/`GRID_*` 来源文件与行号——常数直接从已来源化头文件/board.toml 取证，不臆造新硬件数）。
- 对你报告推荐的屏幕日志/摘要区域几何（若推荐非屏幕方案，也仍建模现有 `early-stage` 故障页/摘要带的几何与环索引作为基准验证器，并在报告说明其对应关系）建立**闭式模型 + 独立逐像素行/逐格模拟参考模型双实现互验**：
  - 参数化区域起点行/列偏移（像素坐标 `origin_x`、`origin_y`，均须非负整数）、列数、行数、cell 像素宽 `cw`、像素高 `ch`（测试用例取从头文件读到的真实 cell 尺寸与若干边界组合）；
  - 验证每个 cell 的每个像素偏移 `addr = FB_BASE + (y + dy)*STRIDE_BYTES + (x + dx)*(BPP//8)` 落在 `[FB_BASE, FB_BASE + FRAME_BYTES)`（且 `<= FB_BASE + RESERVED_SIZE`）、不与 `FAILURE_BAND` 行区间 `[0, FAILURE_BAND_ROWS)` 重叠（当 `origin_y >= FAILURE_BAND_ROWS` 时），并给出最大安全 `cols`/`rows` 闭式公式（`cols_max = (WIDTH - origin_x)//cw`、`rows_max = (HEIGHT - origin_y)//ch`），双实现在多组边界（含 `WIDTH - origin_x` 不整除 `cw` 的余数边界、最后一行/列恰好贴边、超出 1 像素、跨 4G 不相关但 32 位偏移不溢出等）上输出完全一致；
  - 环形文本/行缓冲 wrap 模型：`ring_index`、追加 `k` 行后的有效行集合与输出顺序（最旧→最新）、空缓冲/刚好满/超容量 1 行/多倍容量、索引接近大整数不回绕，与逐行 list 模拟参考实现互验。
- **≥3 个模型变异负例测试**（证明测试能抓几何/环逻辑缺陷，`assertNotEqual` 或 `assertRaises` 明确命中）：例如 (1) 把字节步长误当像素步长（漏乘 `BPP//8`）计算行地址；(2) 忽略 `FAILURE_BAND_ROWS` 让 `origin_y` 从 0 开始导致与故障带重叠却判安全；(3) ring wrap 索引差一（`% cap` 写成 `if idx > cap: idx=0` 或 `>= cap+1`）在满容量边界产生差异。每项选保证受影响的具体参数断言差异存在。
- 测试不访问网络、不读 `/tmp` 或仓库外文件、运行 <5 秒。

## 范围与非目标红线（复核）

- **只允许新建 `docs/early-console-options-analysis.md` 和 `tests/test_early_console_model.py` 两个文件**；既有文件零改动（`git diff --name-status main...HEAD` 恰好 2 个 `A`）。不改 `kernel/patches/`、`drivers/`、`boards/`、`docs/PRE-MORTEM.md`、任何任务卡状态/`docs/TASKS.md`/`docs/STATUS.md`/`docs/SUBSYSTEMS.md`、`tests/test_tasks_board.py` 或任何其它测试文件。
- Python 首行 docstring 风格参考 `tests/test_physmap_padding_model.py`（先读它开头几行，若它带 SPDX 则保持相同 SPDX）。新文件先 `git add` 再跑 `./tools/check`。
- 不接触手机、不调用 `tools/device`、不运行 `fastboot`/`adb`、不绑定 UDP 5140；不合并 `main`、**不 push**（仅本地 commit 到 `feat/T-M1-PRE-03`）、不打 tag。
- 下载到 `/tmp` 的 DTS/驱动文件放本卡专用 `tempfile.mkdtemp(prefix="t-m1-pre-03-")` 目录，完成后删除并在证据里确认清理；不写主仓 `research/xnu` bare 仓与共享 `inputs/`。

## 验证与证据

- `python3 -m unittest -v tests.test_early_console_model` 全过；
- 新文件 `git add` 后 `./tools/check` 全绿、`python3 tools/evidence --check` 通过；
- 证据目录 `/home/zengfan/文档/默认项目/k20pro/调试记录/2026-12-31-early-console-options/`（`README.md`、`结论.md`、脱敏 `commands.txt`、`logs/`（unittest、check、关键补丁与 XNU/DTS 行号摘录、pin 版本与临时文件清理确认）；若写 `evidence.json`：`date`=`"2026-12-31"`、`topic`=`"early-console-options"`，不含 `/home/`，并在主仓运行 `python3 tools/evidence --check --evidence-dir /home/zengfan/文档/默认项目/k20pro/调试记录` 验证无新增 warning）。

## 工作目录与返回格式（WorkBuddy 子代理适配）

- 只在你的专属 worktree `/home/zengfan/文档/默认项目/k20pro/worktrees/T-M1-PRE-03`（分支 `feat/T-M1-PRE-03`）工作。**注意 WorkBuddy 的 Bash 工具没有 `workdir` 参数**：每条 shell 命令都必须以 `cd /home/zengfan/文档/默认项目/k20pro/worktrees/T-M1-PRE-03 && ` 开头（或用 `git -C <worktree>` / 绝对路径）；所有 read/edit/write 工具一律传该 worktree 下的绝对路径。严禁在主仓或其它并行 worktree（`T-M3-PRE-07`、`T-M2-PRE-01`）里写文件。
- 本地提交说明 `docs: analyze early console options after arm_init`（≤80 字符），正文写动机、pin 与源码/补丁行号来源、验证命令与结果、未测项；不 push。
- 完成后最终回复只输出固定结构：
  - 任务：`T-M1-PRE-03`
  - 结果：完成 / 阻塞 / 失败
  - 提交：commit sha 与分支名
  - 验证：单测数、双实现互验与 3+ 变异负例结果、`./tools/check` 测试数、evidence 校验结果
  - 证据/产物：2 个文件路径、证据目录路径、核心结论摘要（蓝标后 `0x9c000000` 映射是否可用、UART 现状、推荐方案一句话）
  - 未测/遗留：open items（真机硬件行为待证项）与未合并 `main` 说明
