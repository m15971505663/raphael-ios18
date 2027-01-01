# T-M1-PRE-06 — UFS 根挂载上电时钟/GDSC/复位序列主机取证与模型

- **状态**：done
- **依赖**：无（纯主机只读源码/DTS 取证 + 上电顺序模型；服务 `T-M1-16` M1 Gate UFS + HFS+ 只读根卷目标）
- **证据**：实现提交 `6b979923e1dd8aee29e8c8433faf1bfa3c030bb1`（分支 `feat/T-M1-PRE-06`，kimi-k3.2-flash 子 Agent 本地提交未 push），经主控 `--no-ff` 合并入本地 `main`（merge commit `34f7b717241aa546f6c311077bad7c437c57130e`）。严格 2 个新增文件（`docs/ufs-init-sequence-analysis.md`、`tests/test_ufs_init_sequence_model.py`），既有文件零改动。主控独立复核：白名单精确、源码事实抽查属实（`sm8150_ufs_xnu_glue.c:251` 确为 `sm8150_ufs_root_mount_read_write`）、在 worktree 独立重跑 `./tools/check` 全绿（997 tests / 79 modules）与模型测试 9 个全过（含 4 组变异负例）；合并后干净 `main` 上 `./tools/check` 全绿。证据归档 `调试记录/2027-01-01-ufs-init-sequence-analysis/`（无新增 warning）。核心缺口：`ref_aux`/`CLKREF`（CBCR `0x77090`/`0x8c000`）与 `UFS_PHY_GDSC`（`0x77004` bit31）未上电、控制器时钟未 `set_rate`、XNU 根挂载接的是 RW 路径且链路停于 PWM-G1，报告已给出最小上电提案文本。
- **未测/遗留**：纯主机预研卡，提案未落驱动代码或 manifest 修改（报告指出的 `manifest.toml` `limits` 文字刷新留后续实施卡一并处理）；9 项硬件状态 open-item 需真机只读回读；未 push `main`。
- **目标**：针对 `PRE-MORTEM.md` D1 与 `storage` manifest 指出的 UFS 真机初始化风险（后端上电时钟/GDSC/复位/PHY 链路时序尚未在真机验证、GDSC/AUX/CLKREF/SMMU/ICE 等缺口未逐项核对），对照 pinned Linux DTS（`sm8150.dtsi`）/Linux UFSHCI 源码与本仓 UFS 驱动实现，梳理 M1 只读根挂载所需的最小上电与控制器/PHY 初始化顺序、明确已覆盖步骤与真实缺口，给出最小上电实施提案与顺序/依赖模型测试。**本卡不改任何驱动源码/补丁/配置。**

## 一句话边界（硬约束）
只允许**新建** 2 个文件（`A` 状态）：`docs/ufs-init-sequence-analysis.md` 与 `tests/test_ufs_init_sequence_model.py`；**既有文件零修改、零删除**。不运行 `tools/xnu-tree`，不读写主仓 `research/` 缓存（bare 只读 `git show` 除外），不碰手机/队列，不 push（仅本地 commit 到 `feat/T-M1-PRE-06`），不合并 `main`。

## 已核实的取证入口与文本红线
- 本仓 UFS 代码（只读）：`drivers/soc/sm8150/ufs/`（`src/sm8150_ufs_backend.c`、`sm8150_ufs_root.c`、`sm8150_ufs.c`、`module.json`、`README.md`）、`kernel/subsystems/storage/manifest.toml`（含 `limits`/`next_action` 与 boot-args）、`drivers/board/raphael/bringup/src/raphael_bringup.c`（bringup 中 UFS/clock 初始化调用顺序）、`drivers/soc/sm8150/clock-rpmh/` 公开接口与 `boards/raphael/board.toml` 中 `[storage]`/`[ufs]`/clock 相关小节（只读，不改）。
- pinned Linux 参考：`pins/linux-reference.toml [mainline]`（`torvalds/linux` commit 与 `paths` 列表先读文件核对）；拉取 `arch/arm64/boot/dts/qcom/sm8150.dtsi`（若引用其它 include 文件可一并拉取）和 `drivers/ufs/host/ufshcd.c`/`include/ufs/ufshci.h`（以及 `drivers/phy/qualcomm/phy-qcom-qmp*` 仅在需要核对 PHY 初始化接口时选择性拉取对应路径到 `/tmp` 本卡 `tempfile` 目录，用完删除并记录清理确认）优先用：
  `gh api -H "Accept: application/vnd.github.raw" "repos/torvalds/linux/contents/<path>?ref=<commit>"`
- pinned XNU 只读参考：`git --git-dir=/home/zengfan/文档/默认项目/k20pro/raphael-ios18/research/xnu/xnu.git show <pin>:iokit/Kernel/IOLib.cpp` 等（仅在核对 `IOMallocContiguous` 或 MMIO `ml_io_map` 映射边界时需要）。
- **文本格式红线**：git 跟踪文本严禁含 `/home/`、`/Users/`（命令示例用 `<linux-tmp>`/`<xnu-cache>` 占位）、废弃旧仓全名（`UniXNU-raphael-iOS18-K20Pro`、`UniXNU-raphael-next`）；DTS/驱动路径**统一写纯文本 `<path>:<行号>`，绝不写 `linux:mainline:...` 前缀**（避免 `tools/check` pin 路径强校验报错）；Python 首行 docstring 或 SPDX。注意 UFS `CAP_64AS`/`dma_free` 已由 `T-M2-20` 合入本地 `main`，读代码以当前分支（含 `T-M2-20`）为准，报告引用的行号按当前分支实际代码标注。

## 必须回答的取证问题（逐条给文件+行号，无证据项明确标 open-item，不臆造）
1. **本仓 UFS 初始化真实调用序列（代码现状）**：
   - 按 `sm8150_ufs_backend_init`（以及 `sm8150_ufs_init`/`sm8150_ufs_root` 入口）源码逐步列出真实函数调用顺序：MMIO map/控制器基址与大小校验 → `reset_core`/电源/复位回调 → PHY 配置（具体写了哪些 PHY 寄存器偏移/值，来源出处）→ `CAPABILITIES` 读取与 `CAP_64AS` 门控检查 → `dma_alloc` 与地址/对齐校验 → `UTRLBA`/`UTMRLBA`（含 `_H`）写入与回读 → `HCE`/host controller enable、IE/UIC 命令序列（link startup `DME_LINK_STARTUP` 是否实现/发送、`NOP`/`QUERY` 或设备描述符读取在根挂载路径哪里做、UFS 设备初始化 `fDeviceInit` flag 是否轮询及超时来源、gear 协商参数来源）→ 块读写 `REQ` 提交与 doorbell 轮询/中断模式（ polled 还是 IRQ，超时值与来源行号）→ 写锁白名单与只读 `vfs_mountroot`（`core/0003`）绑定条件；
   - 把 `kernel/subsystems/storage/manifest.toml` 的 `limits` 和 `next_action` 原文要点列出并与代码核对是否仍准确（主控后续可据此刷新 manifest，本卡不改 manifest）。
2. **clock / GDSC / 复位 / PHY 电源依赖（DTS + Linux 参照）**：
   - 从 pinned `sm8150.dtsi` 找到 UFS 控制器节点（`ufs_mem_hc` 或 label `&ufs_mem_hc` / `ufs@...`）与 PHY 节点（`ufs_mem_phy` / `ufshphy`）：解析 `reg`（控制器基址、PHY 基址与大小）、`clocks`（phandle+clock-id 列表对应的时钟名称——从 `include/dt-bindings/clock/qcom,sm8150.h` 拉取该头文件到 `/tmp` 对照宏名（例如 `gcc_ufs_mem_clk`、`gcc_ufs_mem_phy_clk`、`gcc_ufs_mem_ice_core_clk` 等以真实头文件为准），列出每个 clock-id 的真实宏名与编号）、`resets`、`assigned-clocks`/`assigned-clock-rates`、`phys`/`phy-names`、供电属性（`*-supply`，如 `vdd-hba-supply`/`vdd_phy*` 若有则记录 phandle 名，无则写无）；
   - 对照 pinned Linux `ufshcd`（`ufshcd_init`/`ufshcd_setup_clocks`/`ufshcd_hba_enable`/`ufshcd_link_startup`/`ufshcd_link_startup` PHY/DME 调用）核对这些 clock 中哪些是控制器硬必需、PHY 初始化最少要写哪些状态机步骤；对 GDSC（`gdsc`/`power-domain` 属性，DTS 里若 UFS 节点有 `power-domains` 属性给出 phandle 指向节点名与来源行号；若 DTS 未列独立 GDSC 或归属 RPMh/GCC 电源域说明证据来源，不猜地址）；
   - 对照 `boards/raphael/board.toml` 与本仓 `clock-rpmh` 模块已实现的 GCC/RPMh vote 接口，标明：哪些时钟 vote 本仓已实现/已调用、哪些时钟在 bringup UFS 初始化前**尚未显式 vote 或未确认使能**（例如 `CLKREF` 或 PHY 时钟，按代码证据给结论）、哪些属于 open-item 需后续真机寄存器读取确认。
3. **GIC 未就绪/早期环境的约束与最小上电提案（仅文本）**：
   - UFS 当前 polled 路径在 GIC 中断未配置时是否自洽（核对 doorbell 轮询代码是否纯寄存器轮询、有无调用未初始化的 timer 函数）；
   - 给出推荐的 M1 只读根挂载最小上电检查/实施提案（精确到文件/函数插入点、调用顺序与来源化超时、失败返回码，不重试不盲等；明确哪些可复用现有 portable 模块、哪些属后续单独立项的 glue），并说明它与刚合入的 `T-M2-20` `<4G`/`dma_free` 检查的顺序兼容关系（保持检查在寄存器编程前生效）。

## 模型测试 `tests/test_ufs_init_sequence_model.py`（纯标准库 unittest，<5 秒，离线）
- 顶部命名常量逐个注释来源（DTS clock 偏移/phandle、寄存器位定义、`CAP_64AS` 位、HCE 状态位、超时上限来源行号等）。
- **双实现互验**：建立 UFS 上电步骤状态机（依赖关系表 + 允许执行序列）：一套用**显式拓扑/依赖约束闭式校验器**（任意给定已完成步骤集合判定下一步可执行步骤集），另一套用**顺序执行回放参考模型**（模拟每步执行后状态位寄存器更新/失败返回）；在多组合法/乱序/缺失前置/失败注入步骤序列上断言两模型判定结果完全一致。
- 用真实本仓源码静态断言（测试读取仓库内 `drivers/soc/sm8150/ufs/src/sm8150_ufs_backend.c` 文本，允许读仓库内相对路径文件——本测试在仓库内运行，用 `Path(__file__).resolve().parents[1]` 定位模块源码）核对报告盘点的关键函数/宏在当前代码中真实存在（如 `CAP_64AS` 宏、`dma_free` 回调存在）且不引入对私有文件的依赖。
- **≥3 个模型变异负例**：固定受影响输入断言被测试抓出（例如 (a) 把 `HCE` 使能放到 PHY/时钟 vote 之前（违反上电依赖）的序列模型误判为合法、(b) 跳过 link startup/设备 init 直接读 LBA 依赖模型仍判合法、(c) 时钟 vote 失败被模型当作成功继续后续步骤），用 `assertNotEqual` 或 `with self.assertRaises` 明确断言差异/异常被捕获。

## 验证、证据与交付
- 新文件先 `git add` 再跑干净系统环境：`env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/home/zengfan TMPDIR=/tmp LANG=C.UTF-8 LC_ALL=C.UTF-8 ./tools/check` 全绿；同环境跑 `python3 -m unittest -v tests.test_ufs_init_sequence_model`、`python3 tools/tasks validate --check-board`、`python3 tools/evidence --check`。
- 证据归档 `/home/zengfan/文档/默认项目/k20pro/调试记录/2027-01-01-ufs-init-sequence-analysis/`（`README.md`、`结论.md`、脱敏 `commands.txt`（`<repo>`/`<wt>`/`<tmp>` 占位）、`logs/` 测试输出与 DTS/源码关键行摘录、`/tmp` 下载清理确认）；若写 `evidence.json`：`date="2027-01-01"`、`topic="ufs-init-sequence-analysis"`、无 `/home/`，用主仓 `tools/evidence`（先 `--help`）验证无新增 warning（基线 2 条）。清理 `/tmp` 下载临时文件。
- 本地 commit（message `docs: analyze UFS init sequence and clock prerequisites` ≤80 字符），**不 push、不合并 main**。不碰手机/队列/任务卡状态/`TASKS.md`/`STATUS.md`/`tests/test_tasks_board.py`。只在指定 worktree（见主控 prompt）工作，每次 Bash 先 `cd <worktree>`。

## 最终返回报告格式
```text
任务：T-M1-PRE-06
结果：完成 / 阻塞 / 失败
提交：<commit sha 与分支 feat/T-M1-PRE-06>
验证：<模型测试数与变异负例、./tools/check 测试数、validate/evidence 结果>
证据/产物：<2 个新建文件路径、证据目录路径、已覆盖步骤/未覆盖缺口摘要、时钟与 CLKREF 核对核心结论>
未测/遗留：<未落代码/未真机 UFS 验证、open-item 清单>
```
