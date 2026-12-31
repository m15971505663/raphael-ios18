# raphael-ios18 多 Agent 并行开发协议（主控 / 子 Agent 分工与跨工具派单规则）

> 生效日期：2026-12-31（经当日多轮并行实战验证后固化）
> 适用工具：OpenCode（今日主控环境）与 WorkBuddy（后续主控环境）或任何支持 shell/git 的 AI 编码助手。
> 配套强制文件：根目录 `AGENTS.md`（工程硬规则与安全红线）+ `docs/TASKS.md` 第 1 节工作流（本协议是对它们的执行细化，不放宽其中任何 Gate/刷机/安全约束）。

---

## 1. 一句话原则

> **主控用 k3.2 flash 管卡、派单、把关与合并；子 Agent 用 DeepSeek V4.1 Flash 在各自独立 worktree 里写代码/做任务并本地提交。跨会话、跨工具的协作媒介是「任务卡 + worktree 分支 + 仓库外证据目录 + 固定文本报告」，不依赖某款工具私有的消息回调机制。**

---

## 2. 模型分工（用户指定硬约定）

| 角色 | 指定模型 | 在 OpenCode 中的引用方式 | 在 WorkBuddy / 其它工具中的选择方式 | 职责 |
| --- | --- | --- | --- | --- |
| **主控会话** | **Kimi K3.2 Flash（`k3.2 flash`）** | 用户在主控窗口侧自行切换模型（如选 `k3.2 flash max` 变体亦属同一规则）；主控不改自己的模型配置 | 用户在 WorkBuddy 主控会话的模型选择器选 **K3.2 Flash**（或 `k3.2 flash` 对应项） | 建卡/拆卡、派单、审查与复跑门禁、合并 `main`、改任务卡状态、生成 `TASKS.md`、维护 `STATUS.md`/`SUBSYSTEMS.md` |
| **子 Agent（执行者）** | **DeepSeek V4.1 Flash（DeepSeek V4.1 Flash 1214）** | 每次 `subagent` 调用**显式传** `model = "opencode-go/deepseek-v4.1-flash#high"`（`high` 变体，用户 2026-12-31 指定） | 在子任务/新会话模型下拉选 **`DeepSeek V4.1 Flash`**（1214）；若有推理/思考档位选 **`high`**，无档位概念则直接选该模型 | 只执行自己那一张任务卡白名单范围内的实现/测试/取证，在专属 worktree 本地 commit 并交固定报告 |

模型纪律：
1. **子 Agent 绝不默认继承主控模型**：在 OpenCode 每次调用 `subagent` 都显式带上面的 `model` 参数，保证主控切到 k3.2 flash 后子代理仍固定走 DeepSeek V4.1 Flash。若用户后续明确要求改模型/变体，以用户最新口头指令为准。
2. **额度节约原则**：实现、重复跑测试、大段反汇编/源码阅读等重上下文工作尽量交给子 Agent（DeepSeek），主控（k3.2 flash）保持精简上下文，只做裁决与验证——这在主控平台额度有限时尤为重要。
3. OpenCode 中查精确模型 ID 的方法（不要猜 ID）：用 `tools.opencode.models({query: "deepseek"})` 核对显示名 `DeepSeek V4.1 Flash 1214` 对应的 `id` 与 `variants`。

---

## 3. 角色边界：主控能做什么，子 Agent 绝不做什么

### 主控独占事项
- 新建/拆分/修改 `docs/tasks/<Area>/<ID>.md` 任务卡内容与 `- **状态**` 行（状态机见 §4）。
- 修改 `tests/test_tasks_board.py` 中精确卡集合 `expected_ids()`、精确卡数 `len(cards)` 和钉住的卡状态断言（**精确更新，绝不放宽为 `>=` 或删除断言**）。
- 运行 `python3 tools/tasks generate` 重新生成 `docs/TASKS.md`（**所有人都不手改 `docs/TASKS.md`**），维护一屏 `docs/STATUS.md`，运行 `python3 tools/evidence --write-subsystems-md` 与 `--check` 刷新/校验子系统状态块。
- 审查子 Agent 交付、决定返工/阻塞/通过、`git merge` 合入或拒绝合并到 `main`、清理已合并 worktree。
- 在用户授权后执行 `main` 的 push（子 Agent 默认无权限 push `main`）。

### 子 Agent 硬性禁令
1. **不改状态与共享看板文件**：不改**任何任务卡（包括自己的那张卡）的状态行**、不改 `docs/TASKS.md`、`docs/STATUS.md`、`docs/SUBSYSTEMS.md`、`tests/test_tasks_board.py`（仅当任务卡在白名单里**点名授权某一精确行**——例如 manifest 数变化时 `len(manifests)` 的精确数字 `7`→`8`——才允许只改那一行）。
2. **严格文件白名单**：只新建/修改任务卡「范围」列出的文件；发现范围过大、需要改白名单外的文件（特别是 `board.toml`、pins、ADR、`tools/`、`kernel/module_contract.py` 或别人的测试断言）时**立即停下并在报告中写明所需变更请求主控裁决**，不自行扩范围、不偷偷放宽别人的测试来凑绿。
3. **不碰 git 远端与主线**：只在指定 worktree 的 `feat/<任务ID>` 分支本地 commit；**不合并 `main`、不 push**（除非主控在派发提示词里**显式写明授权普通 push `feat/<ID>` 分支用于 CI**），严禁 `--force`、严禁 tag/Release、严禁 `git reset --hard` 丢工作。
4. **不碰其他工作区**：只写自己的 worktree 与卡内指定的仓库外证据目录；禁止写主仓 checkout 或其它并行任务的 worktree，禁止修改主仓共享的 `research/xnu` bare 缓存（只读 `git --git-dir=<bare> show/grep` 除外）或共享 `inputs/` 内容。
5. **遵守验证分层与刷机红线**：L0 `tools/check` → L1 主机测试 → L2 `xnu-tree verify` → L3 macOS CI 内核/驱动编译链接 → L4 镜像/rootfs 构建哈希 → L5 真机 RAM 冒烟 → L6 持久写入。低层未过不得宣称高层通过，L5 未过不得宣称 Gate 通过；任何写闪存（L6）必须用户显式确认且具备回退。所有触机只能走 `./tools/device`（内置 `/tmp/raphael-device.lock` 跨 worktree 排他锁），禁止裸跑 `fastboot`/`adb` 并行占用手机。

---

## 4. 任务卡状态机与机器校验约束

合法状态（`tools/lib/tasks_board.py`）：
- `todo`：待派发（依赖已满足或明确记录未满足原因）。
- `doing`：**由主控在派发时改为 `doing`**，表示已派出执行中。
- `review`（可选）：执行完待主控验收；也可以直接保持 `doing` 由主控验收时改 `done`（本项目实际采用后者，更简单）。
- `done`：**只能由主控在验收合并入 `main` 后改为 `done`**，且任务卡非状态行正文必须含 `"证据"` 或 `"commit"` 字样（主控统一写 `- **证据**：...` 与 `- **未测/遗留**：...` 两行满足校验并便于阅读）。
- `blocked`：有明确阻塞（写明阻塞事实与解锁条件，不靠无依据重试硬冲）。

机器校验硬约束（`python3 tools/tasks validate --check-board`）：
- 路径 `docs/tasks/<Area>/<ID>.md`，ID 匹配 `^T-[A-Z0-9]+(?:-[A-Z0-9]+)*$` 且**文件名 ID 必须等于首行标题 `# <ID> — <标题>` 的 ID**；`README.md`/`RISKS.md` 不会被当任务卡解析。
- 状态只能取上述 5 个值；依赖图**无环**；括号内的说明会被剥离依赖解析，不要把非依赖 ID 写进依赖字段非括号区。
- `docs/TASKS.md` 字节数受 `tests/test_tasks_board.py` 约束必须 **< 20,000 B**，且必须等于 `tools/tasks generate` 输出（`--check-board` 比对字节一致）。
- `RealRepositoryMigrationTest` 精确断言总卡数、`expected_ids()` 集合和若干指定卡状态；每次建卡/改这些状态都要同步更新它。

---

## 5. 标准建卡 → 提交 → 建 worktree → 派发顺序（防踩坑铁律）

**严格按此顺序执行，不允许颠倒第 1～4 步：**

1. 主控确认 `main` 工作区干净，写好所有新任务卡（要同时派发的直接写 `- **状态**：doing`），需要时更新对应里程碑 `docs/tasks/<Area>/README.md`。
2. **先运行 `python3 tools/tasks generate`** 生成最新 `docs/TASKS.md`。
3. 同步修改 `tests/test_tasks_board.py` 的卡集合、精确总数与状态断言。
4. **然后才执行 `git add`**，把所有新任务卡、`docs/TASKS.md`、`tests/test_tasks_board.py`（以及当批主控直接做的基线/规则改动）一起暂存。**先 `git add` 后 `generate` 会导致生成的 `TASKS.md` 漏进提交**（2026-12-31 实战踩坑：子分支和 `host.yml` 全部报 `TASKS.md is out of sync`）。
5. 在 `main` 上跑 `python3 tools/tasks validate --check-board`、`python3 tools/evidence --check`、`./tools/check` 全绿，然后 `git commit` 建卡到 `main`。**建卡必须先提交进 `main`**，否则新 worktree 里看不到任务卡文件。
6. 为每张要派发的卡建独立 worktree（默认位置在主仓同级 `../worktrees/<ID>`，分支 `feat/<ID>`，默认从当前 `HEAD` 拉出）：
   `python3 ./tools/worktree add <ID>`（脚本可直接执行 `./tools/worktree add <ID>`），随后跑 `./tools/worktree check <worktree绝对路径>` 确认共享私有输入只读软链正确。
7. 按 §6 派发子 Agent；主控记录每张卡的 `<任务ID> ↔ worktree 路径 ↔ 分支 ↔ 子会话 ID（OpenCode 时）` 对应关系，后续验收按此找回分支。

并行期主控自律：并行子任务运行期间，主控**不推进它们的任务卡状态、不改它们的 worktree 文件**，`main` 只在有子任务验收通过时才推进；不同卡之间合并按 §8 串行执行。

---

## 6. 派单方式（按所用工具选择）

### 6A. 在 OpenCode 中（主控窗口 = k3.2 flash）

- 使用内置 `subagent` 工具：
  - `agent`: 写代码/测试/取证用 `"general"`；纯只读搜索调研用 `"explore"`（只读调研不需正式任务卡，也不改文件）。
  - `model`: **显式传 `"opencode-go/deepseek-v4.1-flash#high"`**。
  - `description`: 3～8 字短标签（如 `执行 T-xxx`）。
  - `prompt`: 用 §9.2 的完整模板填写（必须包含绝对 worktree 路径与 `workdir` 纪律）。
- 多张卡并行时**在同一次工具调用批次里同时发出多个 `subagent` 调用**。它们立即后台运行，完成后系统自动给主控推送 `<background-result>` 消息——**主控不要 `sleep`、不要反复读日志轮询子代理进度**；可以利用等待时间做不重叠的只读审查或休息，收到回报再验收。
- **子代理无 `directory` 参数**，默认继承主控 cwd（主仓路径）：因此提示词里必须把「每次 `shell` 显式传 `workdir`、文件工具用 worktree 绝对路径」放在第一条铁律。
- **对同一子会话续跑/返工**：再次调用 `subagent` 工具时**必须同时传 `agent="general"`、`sessionID="<原会话 ID>"`、`model="opencode-go/deepseek-v4.1-flash#high"`、`description` 和 `prompt`**。（实战踩坑：只传 `sessionID` 不传 `agent` 会被工具 schema 拒绝报 `Missing key: agent`）。
- 独立窗口会话（非普通 subagent 委派）才使用 `tools.opencode.session.create` / `session.prompt`，且按工具约束只在用户明确要求跨会话工作流时使用。
- 用户问「某子代理是不是停了」时的**一次性只读诊断**（做完即停，不轮询）：
  - `ps -eo pid,ppid,etime,cmd | grep <worktree或任务关键字> | grep -v grep` 看是否有它刚启动的子进程（如 `gh run watch`、测试进程）；
  - `git -C <worktree> log --oneline -3`、`git -C <worktree> status --short` 和最近文件 mtime；
  - `gh run list -R m15971505663/raphael-ios18 --branch feat/<ID>` 看是不是正在等远端 macOS CI（**`kernel.yml` 跑 15～16 分钟是正常耗时，期间本地没新文件改动看起来像停了，实际是在等 CI**）。不要给正在思考的子会话发打断消息，除非它确实僵死或需要关键纠错信息。

### 6B. 在 WorkBuddy 中（或非 OpenCode 工具中，明日主力场景）

WorkBuddy 的工具 API 与 OpenCode 不同，因此**不要依赖特定的子会话回调 API**，按以下优先级执行：

1. **若 WorkBuddy 支持子 Agent / 并行子任务 / Task 派发功能**：
   - 每个子任务选择模型 **`DeepSeek V4.1 Flash`**（有档位则选 `high`）；
   - 把 §9.2 的完整提示词模板填入对应卡的具体值后作为该子任务的初始指令发出，并行跑多个子任务；
   - 子任务回报后，主控同样按 §8 自己去对应 worktree 查分支与证据独立验收（不只凭子任务文字自报）。
2. **若 WorkBuddy 只有单会话助手或子 Agent 功能不好用（兜底、始终可用）**：
   - 主控负责建卡、建 worktree、改卡状态为 `doing`、跑 `generate` 与门禁、提交到 `main`；
   - 主控为每张卡**直接输出一段完整的、可复制的「子任务执行提示词块」**（用户不用自己组织文字）；
   - **方式一（推荐并行）**：用户在 WorkBuddy 里另开多个并行会话窗口，每个窗口粘贴一段对应卡的提示词，模型选 `DeepSeek V4.1 Flash` 执行；每个窗口在自己的 worktree 里干活、本地 commit 到 `feat/<ID>`，完成后输出固定报告。用户回到主控窗口只需说一句「**验收 `T-xxx`**」（可附报告，也可不附——主控直接查 worktree 的 `git log`/`git diff` 和证据目录就能验）。**所有执行窗口退出后任务成果仍在 git 分支里，主控验收不依赖那些窗口是否还开着**。
   - **方式二（无多窗口时串行/分批）**：主控在当前窗口内每次专注推进一张卡，但仍严格在对应 worktree 分支上工作、按子 Agent 白名单纪律执行，完成后主控再做一次独立验收视角复查（不过这种方式会消耗主控 k3.2 额度，额度紧时优先让多个 DeepSeek 窗口并行干活）。

---

## 7. Worktree、CI、共享资源与真机并发规则

- **并行准入条件**：只并行**任务卡「范围」文件零重叠**的卡；若两张卡都要改 `boards/raphael/modules.toml` 同一行、`module.json` 的同一列表、`tests/test_module_contract.py` 同一期望列表，要么由主控合并白名单或串行派发，要么明确切分到不冲突的子文件/子模块。
- **默认路径保护（Gate 未过前）**：
  - 新候选硬件/GPU 模块在真机验证前**只加入 `modules.toml` 的 `debug` profile**（`T-FW-06` 起 CI 用 `--profile debug` 编译链接 `kernel.macho` 与 `kernel-manifest`，并单独对 `daily` 做非链接编译校验），绝不加入 `daily`/`recovery` 列表；
  - 修改已存在的模块 `sources`/`tests`/`exports` 或 manifest 字段前，先 grep `tests/` 里对该字段的精确列表断言，把「允许同步的精确行」提前写进任务卡白名单（避免子代理面对精确断言失败时违规改测试或被迫还原生成文件）；
  - **M1 单变量真机验证窗口**（如 retry-10）：不修改 XNU 补丁、`board.toml`、boot 链或 `daily`/`recovery` 驱动行为。主机侧证明/分析卡可以并行做，但补丁只写提案文本，待真机单变量结果出来后另立卡经 `tools/xnu-tree` 正式落补丁。
- **源码 mutation 测试规范**：
  - 在 `tempfile.TemporaryDirectory` 复制源码做精确唯一锚点替换（先断言 `source.count(old) == 1`）；
  - 断言**变异源码编译返回码 == 0**（不能用语法错误冒充抓缺陷），再断言**测试二进制运行返回码非零且输出含指定命名断言（如 `FAIL <name>`）**；
  - 若用 Python unittest 子进程测 Python 模块 mutation，子进程只运行**非 mutation 测试类/方法名**（防止 mutation 测试递归调用自身直到超时退出、被误判成“抓到缺陷”）；测试纯 C 模块时直接编译运行变异后的 C 测试二进制最快且天然无递归；
  - 主控验收时可额外跑 1～2 个**未注册的抽查 mutation**，检验测试是否真的覆盖了契约点（本项目多次靠主控抽查抓到了漏测契约）。
- **CI 并发与等待纪律**：
  - `kernel.yml` 的 `concurrency.group` 是 `kernel-${{ github.ref }}`，按分支隔离，不同 `feat/` 分支 push 互不取消；
  - 核对 CI 必须按 **`headSha` 精确等于本次交付 commit sha**（`gh run view <id> -R m15971505663/raphael-ios18 --json status,conclusion,headSha`），不能拿旧 commit 的绿 run 冒充；
  - 等待用分段有界命令 `timeout 540 gh run watch <id> -R m15971505663/raphael-ios18 --exit-status --interval 30`：**外层返回码 124 只代表本地 watch 窗口超时，远端 CI 仍在跑**，用 `gh run view` 看状态续等即可，**绝不因本地超时而空提交重推**（重推会触发 `cancel-in-progress` 取消快好的 CI）；
  - 若合并进 `main` 后与通过 L3 的 commit 在内核构建路径（`kernel/`、`drivers/`、`boards/`、`.github/` 等）`git diff` 为空，可复用该 L3 CI 结论并在任务卡证据里写明这一证明。
- **共享私有输入与临时文件**：
  - `tools/worktree` 把主仓 `inputs/` 软链进各 worktree：`tools/inputs` 可只读校验，但任何测试或 `tools/fetch-inputs` 手工实测**不得写/删共享 `inputs/`**，必须把 `--cache`/`--root`/`--pins-dir` 指向 `tempfile` 临时目录；pin 测试/手工 HTTP 测试全走本地 `127.0.0.1` 夹具或已知临时缓存，不访问外网浪费时间。
  - 大文件临时提取物（dyld 缓存、IPSW 提取件、源码归档）放 `tempfile` 或 `/tmp` 下本任务专用目录，完成前清理干净并在证据里记录清理确认。
  - 严禁提交 Apple IPSW/rootfs/二进制、固件/NV、私有头、完整 strings/机器码 dump、真实序列号/UDID/MAC、SSH 私钥/口令；git 跟踪文件文本不写 `/home/`、`/Users/` 绝对路径或废弃旧仓全名（`tools/check` 会拦截），新文件**先 `git add`** 才会被 `tools/check` 静态规则扫到。

---

## 8. 主控验收与合并清单（不轻信自报）

收到子 Agent 报告后（无论来自 OpenCode `<background-result>` 还是用户转贴/口述「验收 `<ID>`」），主控按序执行：

1. **范围与 git 审查**：
   - `git -C <worktree> status --porcelain`、`git -C <worktree> log --oneline`；
   - `git -C <worktree> diff --name-status main...HEAD`（**三点 diff 是相对 merge-base 比较**，即使 `main` 后续合并了其它不相干卡，这里依然只显示该分支自己的改动）；确认文件严格符合白名单（若有个别无伤大雅但必要的精确断言同步超白名单，主控审查确认未放宽后在任务卡与提交说明里如实记录核准理由，不悄悄掩盖）；
   - 检查 commit message 格式 `area: summary`（≤80 字符），正文含动机、来源/参考、验证命令与结果、未测项；检查无注释死代码、无补丁叠补丁、无未登记私有内容。
2. **独立重跑门禁与测试**：在 worktree 亲自运行 `./tools/check`、卡内指定测试（涉及驱动时加 `./tools/build drivers`），并对关键测试/mutation/证明结论做独立抽查（静态取证抽查原始字节/指令，数学模型可写小段独立参考程序交叉核对核心结论）。
3. **CI 与证据核验**：
   - 需要 L3 的卡用 `gh run view` 核实 `status=completed` 且 `conclusion=success`、`headSha` 正确；
   - 检查仓库外证据目录 `调试记录/<YYYY-MM-DD>-<topic>/`（`README.md`、`结论.md`、脱敏 `commands.txt`、`logs/`、`evidence.json` 如有），在主仓跑 `python3 tools/evidence --check --evidence-dir <工作区调试记录路径>` 确认通过且 warning 数不高于基线（截至 2026-12-31 全仓已有 2 条历史目录字段 warning，新卡应保持 0 新增 warning；`evidence.json` 里若写 `date` 与目录日期前缀一致、`topic` 与目录日期后缀完全一致可避免这类 warning）。
4. **返工 / 阻塞处理**：不通过就不合并——OpenCode 用 §6A 的带 `agent` 续跑方式把具体失败项和证据发回原 `sessionID`；WorkBuddy 多窗口则把返工清单发给对应窗口或新窗口，问题修好后重新走本验收流程。明确外部阻塞则主控改卡为 `blocked` 并写明解锁条件。
5. **通过后的串行合并收口（每次合一张，主控独占）**：
   1. 在 `main` checkout（确认干净）执行 `git merge --no-ff feat/<ID>`（commit message 写明验收依据与边界）；在合并后的干净 `main` 上跑一次 `./tools/check` 与 `tools/evidence --check` 记录真实通过结果。
   2. 主控编辑源任务卡 `- **状态**：done`，补 `- **证据**：...`（功能 commit、merge commit、CI run ID/URL、门禁实测数）与 `- **未测/遗留**：...`，勾选验收项（用 Python 批量替换 `- [ ]` 前先用脚本确认实际数量符合预期，避免断言写错中断流程），同步 `tests/test_tasks_board.py` 对应状态断言；需要时同步 `docs/STATUS.md`（一屏）或其它主控维护文档。
   3. **先运行 `python3 tools/tasks generate`（和需要的 `tools/evidence --write-subsystems-md`），再 `git add`**，跑 `tools/tasks validate --check-board` 与 `./tools/check` 全绿后提交收口 commit（`tasks: accept <ID> into done after master review`）。
   4. 安全清理：`./tools/worktree check <worktree路径>` 通过后 `./tools/worktree remove <ID> --delete-branch`（该工具自带保护：脏工作区或未合并进基线的提交会拒绝删除，永不强删）。远端已 push 的 `origin/feat/<ID>` 分支默认保留，用户要求清理远端分支时再单独删除。
6. **push `main`**：仅在用户明确授权后由主控执行——先 `git fetch origin main` 确认 `origin/main` 是本地祖先（纯快进），再 `git push origin main`（禁 `--force`）。push 后在 `main` 分支用后台有界脚本或手动 `gh run` 跟一下新触发的 CI（`host.yml` 必定触发；改到 `drivers/`、`kernel/`、`pins/xnu.toml` 等触发路径还会触发 `kernel.yml` 和 `userland.yml`），把最终结果汇报用户。

---

## 9. 可直接复制的模板

### 9.1 明日（换到 WorkBuddy 后）主控启动第一句话（用户直接复制发给主控窗口）

```text
你是 raphael-ios18 仓库的主控会话（模型请保持用户选择的 k3.2 flash）。请先阅读根目录 AGENTS.md、docs/AGENT-PARALLEL-PROTOCOL.md、一屏 docs/STATUS.md，并运行 python3 tools/tasks list --active 与 git status --short --branch、git log --oneline -8 了解当前最新代码与任务状态。

本项目的并行规则（详见 docs/AGENT-PARALLEL-PROTOCOL.md）：
1. 模型分工：主控用 k3.2 flash 负责建卡、派单、验收、合并 main 和改任务卡状态；子 Agent 执行任务统一使用 DeepSeek V4.1 Flash（在 WorkBuddy 中由你指定或由我新开窗口时选择该模型）。
2. 派单方式：如果你的工具支持并行子任务/子 Agent，请创建使用 DeepSeek V4.1 Flash 的子任务并行派发，并按你的 worktree 路径规则隔离工作目录；如果你的工具不支持自动子 Agent 或回调，请按 docs/AGENT-PARALLEL-PROTOCOL.md 第 6B/9.2 节，为每张要派发的卡生成「可直接复制到新窗口的完整提示词块」，由我在 WorkBuddy 新开多个窗口粘贴执行（我会把模型选成 DeepSeek V4.1 Flash）。执行窗口本地提交到 feat/<任务ID> 后，我回来对你说“验收 <任务ID>”，你直接到对应 worktree 查分支 diff 和证据目录独立验收。
3. 边界：子 Agent 只改任务卡白名单文件，不改任务卡状态/TASKS.md/STATUS.md；建卡提交必须先跑 tools/tasks generate 再 git add；未通过 Gate 不进 daily 默认路径；不接触手机、不写闪存，除非我明确授权并经 ./tools/device 锁执行。
4. 请先向我简要报告当前 main/远端同步状态、剩余阻塞（尤其是 M1 T-M1-16 retry-10 对 fastboot 的等待）与建议推进顺序，确认后再开始建卡/派发；如需 push 或合并非 main 远端分支先问我。
```

### 9.2 子 Agent 标准任务提示词模板（主控填入 `{...}` 占位后派发或给用户复制）

```text
你是 raphael-ios18 仓库的执行子 Agent，只执行一张任务卡：{任务ID} — {一句话标题}。

【工作目录铁律（最重要）】
你的专属 worktree 绝对路径：{worktree 绝对路径}
分支：feat/{任务ID}（已 checkout，基线 main commit {基线 sha}）。
你的 shell 默认 cwd 可能落在主仓——绝对禁止在主仓改文件、跑 git commit 或写构建产物，也绝对不要碰其它并行 worktree。每次调用 shell 工具都必须显式传 workdir="{worktree 绝对路径}"（或命令先 cd 到该目录并 pwd 自检）；每次 read/edit/write 都必须使用该 worktree 下的绝对路径。

【阅读顺序（最小上下文）】
1. 先读该 worktree 下的 AGENTS.md（按需加载 skill raphael-ios18-dev，若环境支持）。
2. 通读你自己的任务卡 docs/tasks/{Area}/{任务ID}.md（worktree 内副本），严格按其中的范围白名单、非目标/红线、测试要求与验收执行。
3. 只读卡内点名的源码、module.json、manifest.toml、README 与参考文档；不通读历史归档或无关代码。

【纪律与红线】
- 只改任务卡「范围」白名单列出的文件；发现范围不够或需要改白名单外文件/他人测试断言时，立即停下在报告中请求主控裁决，不擅自扩范围、不放宽断言凑绿。
- 绝不修改任何任务卡（含自己的卡状态行）、docs/TASKS.md、docs/STATUS.md、docs/SUBSYSTEMS.md、tests/test_tasks_board.py（除非卡内点名允许改某一精确非状态行）。
- 测试必须能失败：mutation 在临时目录复制源码做唯一锚点替换，断言变异源码编译成功且测试非零退出并命中命名断言（不允许靠语法错误失败或子进程递归超时冒充通过）；报告写真实测试/负例数量，不虚报。
- git 跟踪文件文本不含 /home/、/Users/ 绝对路径、废弃旧仓全名、sudo 口令、私钥、序列号/MAC；不提交二进制、固件、Apple 私有镜像或构建产物；新增文件先 git add 再跑 ./tools/check。
- 不接触手机、不调用 tools/device、不运行 fastboot/adb（除非本卡明确写了主控触机授权），不合并 main、不打 tag/Release、不强推；{在此写明 push 权限：默认写“不 push（仅本地提交）”；若需跑 L3 CI 则写“仅授权普通 push 分支 feat/{任务ID} 到 origin（严禁 --force、严禁 push main）”}。
- 临时下载/提取物放临时目录，完成后清理 GB 级临时文件；仓库共享 inputs/ 和 research/xnu 缓存只读，不写不删。

【提交与证据】
- 所有本地验收命令通过后，在 worktree 内本地 git commit（提交说明 area: summary ≤80 字符，正文写动机、来源/参考行号、验证命令与真实结果、未测项）。提交后确认 git status --porcelain 为空。
- 证据归档到仓库外目录：{工作区调试记录绝对路径}（内含 README.md、结论.md、脱敏 commands.txt（绝对路径替换为 <repo>/<wt> 占位）、logs/ 测试与验证日志；若写 evidence.json，date 填 {YYYY-MM-DD}、topic 填与目录名后缀完全一致的 {topic}，并用主仓 tools/evidence --check --evidence-dir <工作区调试记录目录> 验证无新增 warning）。

【最终返回报告格式（最终回复只输出以下内容）】
任务：{任务ID}
结果：完成 / 阻塞 / 失败
提交：<commit sha 列表与分支名>
验证：<执行的命令与真实结果（./tools/check 测试数、卡内测试、mutation/负例结果、CI run ID 与结论如有）>
证据/产物：<修改/新建文件列表、证据目录路径、关键结论摘要>
未测/遗留：<未验证层级、open items、未合并 main 说明>
```

### 9.3 用户回主控窗口的验收指令（极简）

```text
验收 <任务ID>            （主控自己去对应 worktree/分支查 git diff、重跑门禁、核对证据与 CI，不必贴长报告）
全部验收               （多张卡都已本地提交时，主控逐张按白名单核对后串行合并，不跨卡混合）
```
