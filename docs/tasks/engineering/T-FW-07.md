# T-FW-07 — tools/fetch-inputs 支持 [turnipmetal] pin 归档拉取与哈希/大小校验

- **状态**：done
- **依赖**：无（`pins/gpu-userland.toml [turnipmetal]` 已由主控在 `6caf9f0` 落盘并通过 `test_pins.py` 强校验）
- **证据**：提交 `7b88633863c5420a1e2ab47b34b153aa28edaae0` 经主控 `--no-ff` 合并入 `main`；改动严格 3 个白名单文件（`tools/fetch-inputs` 复用 `_add_archive_item`、`pins/gpu-userland.toml` 仅 `fetch_note` 一行且不含 `inputs/`、`tests/test_fetch_inputs.py` 纯新增 275 行 0 删除行）。源码确认 `_verify_item`/`_fetch_archive` 先比 size 再比 sha256 后 `os.replace`；`worktree check` 与 `tools/inputs`（65 entries）确认共享私有输入未受影响。主控额外用真实 3.59 MB 已核 sha256 的 TurnipMetal 归档起本地 HTTP server，走工具 `collect_items` + `_fetch_archive`/`_verify_item` 单 item 隔离缓存实测：拉取后 `OK`、篡改 1 字节检出 `MISMATCH`、重拉修复回 `OK`（未访问外网、未碰共享缓存）。合并后干净 `main` 上 `./tools/check` 887 tests across 69 modules 全绿，`test_fetch_inputs` 18 tests、`test_pins` 15 tests 通过，`tools/tasks validate --check-board` 与 `tools/evidence --check` 通过。证据归档 `调试记录/2026-12-31-fetch-inputs-turnipmetal/`。
- **未测/遗留**：CLI 全量 `--fetch` 会遍历全部 pins（含 XNU/LLVM 等 git 大仓），本卡测试与主控实测均按单归档/本地夹具验证，未做全量 pins 外网拉取；缓存文件名由 `archive_url` 哈希/文件名派生（`releases/<commit>.tar.gz`），vendor 任务消费后仍须自行记录 `Origin`/`ORIGIN.toml`（pin `fetch_note` 已写明）。
- **目标**：让仓内统一私有输入获取工具 `tools/fetch-inputs` 支持 `pins/gpu-userland.toml` 新增的 `[turnipmetal]` 归档 pin（复用现有 `_add_archive_item` 归档获取/缓存/校验管线，不另写平行下载器），使其按 `archive_url` 下载并强制核对 `archive_sha256` 与 `archive_size` 后进入 gitignored 私有缓存；同时更新 pin 中的 `fetch_note` 文本说明并用本地 HTTP 夹具测试覆盖成功与失败路径。
- **一句话边界**：纯 Python 工具与本地 mock 测试；测试与验收不访问外网，不修改任何驱动/内核/manifest/任务卡。

## 已核实现状（主控已只读核对）

- `pins/gpu-userland.toml` 现有 `[turnipmetal]` 关键字段（值均为合法实测值）：
  - `url = "https://github.com/yzddmr6/TurnipMetal"`（仓库主页 URL；**下载归档请用 `archive_url`**）
  - `commit = "c84ebbe5011923757825a0e3c980fcba08983913"`、`version = "1.1.0"`
  - `archive_url = "https://github.com/yzddmr6/TurnipMetal/archive/c84ebbe5011923757825a0e3c980fcba08983913.tar.gz"`
  - `archive_sha256 = "dfe0b02f0c47c5a4ac8c8b3a3b7aeda0a3896e586a4b2760b9de40fdf73cc607"`、`archive_size = 3593965`
  - `fetch_note` 当前写着：`"tools/fetch-inputs currently auto-fetches [mesa] and [llvm] only; B1 vendor tasks must download archive_url into a temporary directory and verify archive_sha256/archive_size before copying selected files."` —— 本卡落地后这句话过时了，需更新为真实说明（见范围）。
- `tools/fetch-inputs` 已有现成的归档获取辅助 `_add_archive_item(items, errors, where, label, url=..., sha256=..., size=...)`（现有 `wpa_supplicant`、`ldid`、`dropbear`、`python.package` 都在用它，内部统一处理缓存路径、下载临时文件、hash/size 校验与 `--check` 不联网语义）。在 `build_items`（约第 293–299 行）读取 `gpu-userland.toml` 的位置现在只做了：
  `_add_git_item(..., "mesa", ref_key="tag")` 和 `_add_git_item(..., "llvm", ref_key="tag")`。
- `tests/test_fetch_inputs.py` 的测试 fixture（约第 122 行）自写了一份迷你 `gpu-userland.toml`（只含 `[mesa]` 与 `[llvm]`，**不含 `[turnipmetal]`**），并用本地 fixture git/HTTP 服务测试 `--check`/`--fetch` 与并发缓存安全（同文件已有 `http.server` 或本地 HTTP server 夹具模式，读该文件现有夹具直接复用）。

## 范围（只允许修改这 3 个文件，除此之外零改动）

1. `tools/fetch-inputs`：
   - 在 `gpu-userland.toml` 处理块中读取 `table = data.get("turnipmetal")`；若 `table` 是 `dict`（非空），调用现有 `_add_archive_item` 添加归档项：
     `_add_archive_item(items, errors, where, "turnipmetal:<version或标签>", url=table.get("archive_url"), sha256=table.get("archive_sha256"), size=table.get("archive_size"))`（具体 `label` 字符串要与 `_add_archive_item` 现有 label 命名习惯一致且不与其它项冲突——读 `_add_archive_item` 如何由 label 派生缓存文件名，确保 label 安全且唯一，例如 `"turnipmetal"` 或 `"turnipmetal-" + version`，并在测试中固定预期）；
     `size` 参数传入 `table.get("archive_size")`（先确认 `_add_archive_item` 形参名是否就是 `size`——前面 grep 看到 `size=table.get("size")` 用法，照现成调用方式传）。
   - **当 fixture/旧配置没有 `[turnipmetal]` 表时保持向后兼容**（`if isinstance(table, dict) and table:` 才添加，不强制报错）——因为 `test_fetch_inputs.py` 现有部分 fixture 不带该表，这样向后兼容且不要求无 TurnipMetal 的 fixture 强行提供它；当 `table` 存在但字段缺失/类型不对时交给 `_add_archive_item` 现有的错误校验路径报错（不静默跳过坏配置）。
   - **不改** `_add_archive_item` 自身的下载/哈希/缓存原子写语义（它已经实现了临时文件+校验后入库与并发缓存锁，直接复用；先读一遍确认 `size` 校验确实生效——若 `_add_archive_item` 内部只用 sha256 不校验 `size` 或已有 size 校验，照实处理并在报告中写明；不要删除任何已有校验）。所有路径仍落在工具既有的 gitignored 缓存目录下，绝不写入仓内跟踪目录。
2. `pins/gpu-userland.toml`：**只允许修改 `[turnipmetal]` 表内的 `fetch_note = "..."` 这一行字符串**（其它所有行、注释、数组、字段一律不动）：
   - 新字符串准确写明：`tools/fetch-inputs` 现已通过 `--check`/`--fetch` 以 `archive_url`/`archive_sha256`/`archive_size` 校验缓存 TurnipMetal 归档；B1 vendor 任务在从该归档复制选定的 MIT/BSD 文件后仍须按 ADR-0004 记录 `Origin`/`ORIGIN.toml` 与 SPDX（英文短句，字符串内**严禁出现子串 `inputs/`**——`test_pins.py` 的 `PRIVATE_VALUE_PATTERNS` 禁止任何 pin 字符串匹配 `(?:^|/)inputs/`，写 `fetch-inputs` 可以，写 `cache/inputs/...` 会被拒！）。
3. `tests/test_fetch_inputs.py`：
   - 复用该文件已有的本地 fixture server/测试辅助模式，新增测试（不访问外网）：
     - **存在 `[turnipmetal]` 时**：`--check` 在缓存未填充时返回 MISSING 非零且不打开任何下载请求（用计数 server 请求数或现有检查方式断言 0 次网络请求）；`--fetch` 对本地 HTTP server 提供的有效归档字节（内容在测试里用 `tarfile` 在临时目录动态打包几个假 `.c` 文件生成小 tar.gz，算出其真实 `sha256` 与 `size` 写进测试 fixture pin）执行成功（rc=0）并落缓存；随后再次 `--check` 返回 rc=0；
     - **坏 sha256 负例**：pin 中写正确 `size` 但故意写错 64 位 hex `archive_sha256` → `--fetch` 非零失败、缓存目标文件不存在（或仍保持旧有效版本不被坏文件覆盖）、再次 `--check` 不报 OK；
     - **坏 size 负例**（若现有 `_add_archive_item` 支持 size 校验）：故意写错误 `archive_size` → `--fetch` 非零失败且不产生已验证缓存项（若现有 `_add_archive_item` 不支持 size 参数校验，不要为加测试去重写整个下载器——先读源码确认其签名与行为，按真实能力测试并在报告与 `fetch_note` 中准确描述校验的是 sha256 还是 sha256+size；若支持就测 size 失败）；
     - **半截/损坏下载不污染缓存**：本地 server 返回 HTTP 200 但字节被截断（`size`/`sha256` 不符）→ `--fetch` 失败，缓存目录不留下被当作有效的文件；随后 server 恢复正常字节，再次 `--fetch` 成功；
     - **无 `[turnipmetal]` 的 `gpu-userland.toml`**：行为与改动前完全一致（原有用例继续通过即证明）。
   - 不得删除或放宽 `tests/test_fetch_inputs.py` 任何现有测试断言；原有测试数只能增加不能减少。

## 非目标 / 红线

- **禁止修改除白名单 3 个文件以外的任何文件**：不改 `tests/test_pins.py`（现有 `test_pins.py` 对 `fetch_note` 只要求非空字符串，你的新文本自然满足）、不改其它 `pins/` 文件、不改 `drivers/`、`kernel/`、`boards/`、`docs/`、任何任务卡/`docs/TASKS.md`/`docs/STATUS.md`/`docs/SUBSYSTEMS.md`、`tests/test_tasks_board.py`。状态由主控统一维护。
- 测试与本地验证**禁止访问外网真实 URL**（测试里的 pin URL 全部指向测试临时启动的本地 `127.0.0.1` server；注意 git 文件里 `http://127.0.0.1:...` 仅写在测试运行时字符串/fixture 生成代码中——先确认 `tools/check` 是否允许测试文件含 `127.0.0.1` 字符串，现有 `tests/test_fetch_inputs.py` 本来就有本地 server 测试并已通过 `./tools/check`，照它现有写法写即可；`pins/gpu-userland.toml` 里的 `archive_url` 保持原官方 `https://github.com/...` 不改）。
- 不接触手机、不调用 `tools/device`；不 push（本卡不修改 `kernel.yml` 触发路径，本地验证充分），不合并 `main`。
- git 文件文本不含 `/home/`、`/Users/`、旧废弃仓全名、sudo 口令、私钥、序列号/MAC。新文件正常无（只改现有 3 个已跟踪文件，仍跑全量 `./tools/check`）。

## 验收

- [x] `git diff --name-only main...HEAD` 严格只有 3 个文件：`tools/fetch-inputs`、`pins/gpu-userland.toml`（diff 仅 `fetch_note` 一行）、`tests/test_fetch_inputs.py`；`git status --porcelain` 干净。
- [x] `python3 tests/test_fetch_inputs.py`（或 `python3 -m unittest -v tests.test_fetch_inputs`）全过，原有测试数不减少、新增 turnipmetal 成功/缺缓存不联网/坏 sha/截断下载恢复/（支持时）坏 size 用例全过；`python3 -m unittest -v tests.test_pins` 全过。
- [x] 额外本地实测（真实 pin、不污染 gitignored 真实缓存——用 `tools/fetch-inputs --help` 查看是否有 `--cache`/`--root` 参数把缓存指向 `tempfile` 临时目录，避免改动工作区私有输入状态）：用真实 `pins/gpu-userland.toml` 跑 `tools/fetch-inputs --check`（若私有输入未填充则如实记录 MISSING 退出码而非谎报 OK）并在临时缓存目录跑一次 `--fetch` 验证真实归档拉取后 sha256 匹配（如果工具没有临时 cache 参数或有联网限制，用本地 HTTP 代理/测试模式验证后如实记录；**严禁**因拉取修改 gitignored 本机私有 lock 文件）。
- [x] `./tools/check` 全绿；`python3 tools/tasks validate --check-board` 通过；`python3 tools/evidence --check` 通过。
- [x] 证据归档工作区 `调试记录/2026-12-31-fetch-inputs-turnipmetal/`（`README.md`、`结论.md`、脱敏 `commands.txt`、`logs/`；若写 `evidence.json`：`date`=`"2026-12-31"`、`topic`=`"fetch-inputs-turnipmetal"`，用主仓 `tools/evidence --check --evidence-dir` 验证 OK 且无新增 warning）。

## 工作目录与报告纪律

- 只在 worktree `/home/zengfan/文档/默认项目/k20pro/worktrees/T-FW-07`（分支 `feat/T-FW-07`）工作，每次 `shell` 显式传 `workdir`；不要碰主仓 checkout 或其它并行 worktree。`tools/worktree` 把主仓 `inputs/` 以符号链接共享给了 worktree——**跑 `tools/fetch-inputs` 时不要默认往共享 `inputs/` 写/删真实私有输入**！先读 `tools/fetch-inputs --help` 与源码确认它的缓存目录参数（如 `--cache`/`--cache-dir`/`--inputs-dir` 或环境变量），测试与实测缓存一律指向 `tempfile` 临时目录，避免干扰主仓或其它任务共享的 `inputs/` 内容！（这点很重要，测试自身已在 `tempfile` 临时 root 下跑，但手工实测真实 pin 时也务必指定临时缓存目录。）
- 完成后本地提交（`tools: support turnipmetal archive pin in fetch-inputs` 或类似，`area: summary` ≤80 字符，正文含动机/参考/验证/未测项），不 push、不合并 `main`。
- 返回固定报告：`任务 / 结果 / commit sha / 验证命令与结果（含新增测试数、_add_archive_item 是否校验 size 的源码事实） / 证据路径 / 未测与遗留`。
