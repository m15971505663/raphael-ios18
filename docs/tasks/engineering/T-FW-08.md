# T-FW-08 — tools/device 受控队列执行器 queue-run（夜间无人值守 RAM 实验执行底座，严格白名单）

- **状态**：done
- **依赖**：T-FW-03（已完成：设备全局文件锁 `/tmp/raphael-device.lock` 与 `tools/lib/file_lock.py`）
- **证据**：功能提交 `edd615c`（完整 sha 见 merge commit 第二父 `git rev-parse` 记录）经主控 `--no-ff` 合入 `main`（严格 3 文件：A `tools/lib/device_queue.py`、A `tests/test_device_queue.py`、M `tools/device` 仅加 loader/`cmd_queue_run`/`_device_needs_lock` False 分支/parser/dispatch）。主控独立复跑 worktree 73 项 device 相关测试 OK 与 `./tools/check`（961 tests/75 modules，rc=0）；主控对抗抽查直接调用 `run_queue` 投喂 3 个恶意任务（额外参数键、`artifacts/` 外 symlink 镜像、错误 sha256）全部 `rejected` 且零子进程调用，合法任务以干净 argv（`shell=False`、无 `--config`/`--device-lock`）执行一次。合并后 `main` `./tools/check` 全绿（965 tests/76 modules）。证据归档 `调试记录/2026-12-31-device-queue-runner/`。
- **未测/遗留**：尚未在宿主机真实 USB/手机链路上以宿主机终端运行 `queue-run`（WorkBuddy 内无 `/dev/bus/usb`），真机 L5 队列执行需用户在宿主机终端启动后验证；仅支持 `state` 与 `ram-boot` 两类任务，不支持也不允许任何 flash/erase/reboot/SSH/overlay 入队；夜间自动回 fastboot 依赖后续 `T-M1-37` 镜像与 L5 验证。
- **目标**：给 `tools/device` 增加 `queue-run` 子命令与 `tools/lib/device_queue.py` 实现：**由用户在宿主机普通终端启动一次**（WorkBuddy 沙箱因 `/dev/bus/usb` 不可见无法直接跑 fastboot），执行器轮询共享队列目录中的原子 JSON 任务单，**只执行白名单内的只读 `state` 和固定校验的 RAM-only `ram-boot`**（绝不执行任何 flash/erase/format/oem lock/fetch/reboot/任意命令），每次设备子命令都通过标准 `tools/device` CLI 子进程调用（由其各自获取全局设备锁，避免空闲时长时间占锁及嵌套锁死锁），把结构化结果原子写入 `outbox/`，支持任务上限、空闲超时和 `STOP` 文件优雅退出，供主控在夜间通过共享文件系统投递单变量实验任务并读取结果。
- **范围**：只允许新建 `tools/lib/device_queue.py` 与 `tests/test_device_queue.py`（`A`），仅修改 `tools/device` 指定位置（`M`）；不改任何测试既有文件、不改任务卡状态/`docs/TASKS.md`/`docs/STATUS.md`。
- **非目标**：不实现任意 shell 执行、不支持 `flash`/`erase`/`reboot`/`overlay`/`ssh` 入队、不自动重试失败任务（一次执行一次记录，绝不盲刷）、不碰真机测试（本卡全部测试用假 runner 或临时假脚本，严禁访问 USB/fastboot/UDP 5140）、不自动推送 git。

## 已核实的 `tools/device` 结构与约束（主控已读源码）

1. `tools/device` 是可直接加载的 Python 脚本（`SourceFileLoader` 加载模式见 `tests/test_device_lock.py:11-19`）。`main(argv)`（约 `:2492-2580`）在 `_device_needs_lock(args)` 为 True 时用 `fl.exclusive_file_lock(lock_path, ...)` 包住 `_dispatch()`；`_dispatch()` 通过 `if args.command == ...` 分发到 `cmd_<name>(args)`，子命令 parser 在 `build_parser` 中用 `sub.add_parser(..., parents=[base, ...])` 注册（注意 `base` 已经定义了 `--root`、`--config`、`--device-lock`、`--wait-lock` 等公共参数——**不要重复添加同名参数导致 argparse 冲突**！参考现有 `state_p` 写法：`state_p = sub.add_parser("queue-run" 对应, parents=[base, ...])`）。
2. `_device_needs_lock(args)`（约 `:2130-2148`）当前对 `cmd in (None, "state")` 或 `dry_run` 等返回 `False`，其余默认 `True`。本卡 `queue-run` 要求返回 `False`，原因必须写注释说明：**`queue-run` 本身不直接打开 USB/fastboot/UDP 5140，它只通过 `subprocess` 调用 `[sys.executable, str(root / "tools" / "device"), ...]` 子进程；每个子命令子进程自行获取 `/tmp/raphael-device.lock` 全局锁**。这样既不长时间空闲占锁，也杜绝父进程持锁子进程等锁的自死锁。`tests/test_device_lock.py` 既有 `touch_cases`/`no_touch_cases` 列表未包含 `queue-run`，不用修改该文件也会通过，你新建的 `test_device_queue.py` 必须显式断言 `_device_needs_lock(queue-run args)` 为 `False` 且 `state`/`ram-boot` 等原有命令策略不变。
3. `tools/device state --json` 与 `tools/device ram-boot ... --json` 均向 stdout 打印**纯 JSON**（`json.dumps(...)`，`ram-boot` 的 `evidence.json` 写到 `--evidence-dir` 解析出的 `<YYYY-MM-DD>-<topic>` 目录，并把 `observation.evidence_dir` 等放入 stdout JSON 的 `result` 字段——读 `tools/device:2048-2075` 核实 JSON 顶层字段）。
4. `ram-boot` 自身已内置保护（`tools/device:1900-2025`）：校验 boot v0/v2 镜像格式和 `board.toml` boot 分区大小、读取并校验 `--rollback-index`（默认 `<root>/artifacts/boots/index.json`）、探测 fastboot 设备存在（不在 fastboot 直接报错返回非零，**不会盲刷**）、只执行 `fastboot boot <image>`（有 `_assert_ram_boot_only` 检查）、绝不写闪存。`--observe SECONDS` 会写 `evidence.json`/`timeline.jsonl` 并可选录前 `min(observe,30)` 秒摄像头。
5. 仓库已有 `tools/lib/file_lock.py`（供 `exclusive_file_lock` 复用）。在 `tools/lib/device_queue.py` 或 `tools/device` 中加载它的方式与 `tools/device` 的 `_load_file_lock_module()` 保持一致（用 `Path(__file__).resolve()` 定位 `file_lock.py`，不依赖当前 cwd）。

## `queue-run` CLI 参数（在 `tools/device` `build_parser` 中注册）

- 子命令名：`queue-run`。继承 `parents=[base]`（自动带 `--root`、`--config`、`--device-lock`、`--wait-lock` 等；**`cmd_queue_run` 忽略 `--config` 不做设备配置读取**，队列执行器用自己的显式参数，绝不把 `--config` 或 `--device-lock` 透传给子进程 argv）。
- 自有参数（命名与默认值如下，全部做严格范围校验，非法值报 `DeviceError` 或返回 `EXIT_USAGE`（非零）且不执行任何任务）：
  - `--queue-dir PATH`（必填）：队列根目录绝对/相对路径（内部转 `resolve()`）。目录布局固定为 `<queue-dir>/{inbox,running,done,outbox,logs,evidence}`（不存在时用 `mkdir(parents=True, exist_ok=True)` 创建；禁止把文件删了重建已有目录）。
  - `--max-jobs N`（可选 int，默认 `8`，合法范围 `1..64`）：单次 worker 运行最多处理的任务单数（含被拒绝的任务单，防止坏任务刷屏死循环——上限含义是“消费队列槽位预算”，不是只计成功执行数）。超范围返回非零。
  - `--idle-timeout SECONDS`（可选数值，默认 `900`，合法范围 `5..7200`）：队列空闲（inbox 无可处理新任务）时最长等待秒数，超时即退出 worker。
  - `--poll-interval SECONDS`（可选数值，默认 `1.0`，合法范围 `0.1..30`）：空闲轮询间隔（用 `time.sleep` 分段睡或单次睡均可，但若 `STOP` 出现需在当前轮询间隔内退出）。
  - `--once`（`action="store_true"`）：只处理启动时及处理过程中 `inbox/` 里已存在的任务（受 `--max-jobs` 约束），当 `inbox/` 为空时立即退出，不等 `--idle-timeout`。

## 队列文件协议与防重放/防并发

- **任务文件名与 ID**：`<job_id>.json`，`job_id` 必须匹配 `^[a-z0-9][a-z0-9-]{0,63}$`（拒绝 `/`、`..`、大写、下划线、空字符串等任何路径穿越或非规范字符）。文件名 stem 必须与 JSON 内的 `"id"` 完全一致。
- **原子写入与认领**：主控外部写任务时先写临时文件再 `os.replace` 进 `inbox/`。worker 认领任务时**必须把 `<queue-dir>/inbox/<name>.json` 用 `os.replace` 原子移动到 `<queue-dir>/running/<name>.json`** 后再读取解析（若 `os.replace` 因文件已被他人移走抛 `FileNotFoundError` 则跳过该候选，不算错误）。严禁在 `inbox/` 原地读后直接执行。
- **防重放（同一 job_id 绝不执行两次）**：认领前先检查 `<queue-dir>/outbox/<job_id>.json` 或 `<queue-dir>/done/<job_id>.json` 是否已存在；若已存在，**绝不执行**，用 `os.replace` 把 inbox 文件移到 `done/`（或仅移走且保留已有 outbox 不覆盖——选定一种清晰行为并在测试中验证 outbox 已有结果不被篡改/覆盖！）。**注意不能使用 `unlink`/`remove` 删除文件**（既保护可审计性，也避开环境 safe-delete 钩子问题），所有清理/流转只用 `os.replace` 移动到 `done/` 或 `running/`。
- **防多 worker 并发**：启动时在 `<queue-dir>/runner.lock` 上用 `tools/lib/file_lock.py` 的排他非阻塞锁（参考 `exclusive_file_lock(lock_path, wait_s=0.0, ...)` 用法——先读 `tools/lib/file_lock.py` 签名，按其真实参数调用）持有整个 worker 生命周期；第二个 worker 在 `runner.lock` 被占时立即失败退出（rc 非零）且不消费任何任务。
- **优雅停止**：检查 `<queue-dir>/STOP` 文件是否存在（只看存在性，不读取不删除）：在处理每个新任务之前及每次空闲轮询时检查；存在则停止认领新任务、把 `STOP` 留在原地，干净退出并返回 rc=0（输出摘要含 `"stopped_by_file": true`）。进行中的那一个子任务让它按超时正常完成，不强杀。

## 任务单 JSON schema（严格键白名单，多一个未知键就拒绝执行）

通用字段：`"id"`（str，匹配文件名）、`"kind"`（str，只允许 `"state"` 或 `"ram-boot"`）。**所有 kind 都不允许** `--config`、任意 `args`/`argv`/`cmd`/`command`/`shell` 字段、`flash`/`erase`/`partition`/`fastboot_args` 等——验证器实行**精确允许键集合**校验（`set(obj.keys()) <= ALLOWED_KEYS[kind]` 且必需键存在），多任何未知键直接判为 `rejected`（写 outbox 结果 `"status": "rejected"`、`"executed": false`、`"error": ...`，移动任务到 `done/`，**绝不调用子进程执行器**，然后继续处理后续任务）。

- **`kind == "state"`**：
  - 允许键集合：`{"id", "kind"}`（仅此 2 个）。
  - 调用子进程 argv：`[sys.executable, str(repo_root / "tools" / "device"), "state", "--json"]`（其中 `repo_root` 为 `--root` resolve 后的路径，默认仓库根；`repo_root / "tools" / "device"` 必须是文件，否则报错退出）。
  - 超时：`subprocess` timeout 取 `30` 秒（有界操作预算，写常量注释说明为本地进程超时上限、非硬件延时）。
- **`kind == "ram-boot"`**：
  - 允许键集合：`{"id", "kind", "image", "expected_sha256", "observe_s", "expect", "camera", "strict"}`。
  - 必需键：`"image"`（str）、`"observe_s"`（int，注意 `bool` 是 int 子类必须显式排除 `isinstance(x, bool)`，范围 `1..300` 秒，操作预算上限，注释说明非硬件常量）。
  - 可选键校验：
    - `"expected_sha256"`：若提供必须是匹配 `^[0-9a-f]{64}$` 的字符串；执行器在调用子进程前**自己用 `hashlib.sha256` 读取镜像文件计算 sha256** 比对，不一致立即写 `rejected` 结果且**不启动 ram-boot 子进程**（测试必须覆盖此负例）。
    - `"expect"`：若提供必须是 `{"udp", "usb-ecm", "boot-okay", "none"}` 之一，默认 `"boot-okay"`。
    - `"camera"`：若提供必须是严格 `bool`（`type(x) is bool`），默认 `False`。
    - `"strict"`：若提供必须是严格 `bool`，默认 `False`（若 true 则追加 `--strict`）。
  - **镜像路径安全**：`image` 解析成绝对路径 `p = (repo_root / image).resolve()`（若 `image` 本身是绝对路径 `Path(image).resolve()` 亦可，但最终必须满足 `p.is_relative_to(repo_root.resolve() / "artifacts")`（Python 3.12 支持 `is_relative_to`）且 `p.is_file()`；不在 `<root>/artifacts` 下（例如 `/etc/passwd`、`../../`、软链接指向外部）一律 `rejected` 不执行）。
  - 子进程 argv（`shell=False`，列表形式，所有路径由执行器控制，绝不拼 shell 字符串）：
    `[sys.executable, str(device_script), "ram-boot", "--image", str(p), "--observe", str(observe_s), "--evidence-dir", str(queue_dir / "evidence"), "--topic", f"job-{job_id}", "--log-out", str(queue_dir / "logs" / f"{job_id}.log"), "--expect", expect, "--json"]`
    加可选 `--camera str(queue_dir / "logs" / f"{job_id}-camera")`（仅 camera=True）与 `--strict`（仅 strict=True）。
  - 子进程超时预算：`observe_s + 120` 秒（派生上限 = 观测窗口 + 120s fastboot/收尾裕量，写注释说明推导来源，非硬件时序）。

## 子进程执行与结果落盘

- 默认真实执行函数用 `subprocess.run(argv, capture_output=True, text=True, timeout=timeout_s, cwd=str(repo_root), env=<干净环境>)`（`shell=False`；干净 env 用 `os.environ` 去掉 `PYTHONPATH`/`PYTHONDONTWRITEBYTECODE` 并设 `PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin`、保留 `HOME`/`TMPDIR`/`LANG`，避免 WorkBuddy `sitecustomize` safe-delete 注入影响子进程——在注释中说明原因）。
- **可测试性依赖注入**：`device_queue.py` 的核心 worker 函数（如 `run_queue(...)`）必须接受可选注入参数（例如 `run_subprocess=None` 默认可调用对象、`sleep_fn=None`、或等价清晰接口），使得单元测试可以传入**假 `run_subprocess`** 返回预设的 `subprocess.CompletedProcess(args, returncode, stdout, stderr)` 而不启动任何真实进程；同时提供少量用**临时目录里自建的无害 Python 假脚本**（不是仓库的 `tools/device`！通过参数或 mock `repo_root` 指向 fixture 根目录）走真实 `subprocess.run` 验证 JSON 解析、超时捕获（`subprocess.TimeoutExpired`）和非零 rc 处理。**测试严禁运行真实 `tools/device ram-boot`、严禁调用 fastboot、严禁绑定 UDP 5140！**
- 子进程结果解析：`stdout` 能 `json.loads` 则作为 `"result_json"` 存入 outbox；解析失败不崩溃，记 `"result_json": null` 并保留截断后的 `"stdout_tail"`/`"stderr_tail"`（各最多 2000 字符，避免超大输出撑爆 JSON；注意原始日志文件已由 `--log-out` 保存）。捕获 `subprocess.TimeoutExpired` 写 `"status": "timeout"`、`"timed_out": true`；其他正常返回写 `"status": "ok"`（子进程 rc==0）或 `"status": "error"`（rc!=0），outbox 里统一记录：`"id"`, `"kind"`, `"status"`（`ok`/`error`/`timeout`/`rejected`）, `"executed"`（bool）, `"rc"`（int 或 null）, `"started_utc"`, `"finished_utc"`, `"elapsed_s"`, `"command_argv"`（列表原样记录便于审计，不含敏感环境变量）, `"result_json"`, 及失败时的 `"error"`。
- outbox 写入 `<queue-dir>/outbox/<job_id>.json`：先写 `<queue-dir>/outbox/.<job_id>.<pid>.tmp` 并用 `os.replace(tmp, final)` 原子替换（若该 `<job_id>.json` 已存在则遵循防重放规则不覆盖），权限 `0o600`（`os.chmod`）。处理完一个任务后用 `os.replace` 把 `running/<job_id>.json` 移到 `done/<job_id>.json`（确保崩溃残留 `running/` 文件在 worker 启动时**不会被自动重新执行**——启动时可把残留 `running/*.json` 直接标成 `"status": "error"`、`"error": "interrupted/stale running job from previous worker"` 写入 outbox（若 outbox 尚不存在）再移入 `done/`，**绝不重跑未知完成度的设备任务**！这是一条关键安全规则：中断后的 boot 任务绝不能自动重放！）。
- worker 退出码：只要 worker 自身正常运行完成（`--once`、达 `--max-jobs`、空闲超时或 `STOP`），返回 `0`（单个子任务失败只记录在 outbox，不让 worker 异常退出；若所有处理的任务全部失败也返回 `0` 并在末尾摘要说明计数，或者选定清晰单一规则并测试——建议：**worker 正常跑完返回 0，只有参数非法/锁冲突/IO 初始化失败返回非零**，写进 docstring 和测试）。结束时向 stdout 打印一行简短 JSON 摘要（如 `{"processed": N, "ok": ..., "error": ..., "rejected": ..., "timeout": ..., "stopped_by_file": bool, "reason": "once"|"max-jobs"|"idle-timeout"|"stop-file"}`）。

## `tools/device` 允许修改位置（白名单内唯一 `M` 文件）

`tools/device` 只允许以下改动：
1. 在 `main` 的 `_dispatch` 内新增 `if args.command == "queue-run": return cmd_queue_run(args)` 分支；
2. 定义 `cmd_queue_run(args)`（可放在 `cmd_smoke` 附近）：加载/调用 `tools/lib/device_queue.py` 的 `run_queue`（用 `importlib` 从 `Path(__file__).resolve().parent / "lib" / "device_queue.py"` 加载，参考 `_load_file_lock_module()` 写法），把 `--queue-dir`/`--max-jobs`/`--idle-timeout`/`--poll-interval`/`--once`/`--root` 传给它，捕获 `DeviceError` 按现有风格输出并返回非零；
3. 在 `build_parser` 中新增 `queue-run` 的 `sub.add_parser` 及上述参数（不重复添加 `base` 已有参数）；
4. 在 `_device_needs_lock` 中显式处理 `cmd == "queue-run"` 返回 `False` 并附注释。
不要改动 `ram-boot`、`state`、`reboot` 或 `_assert_ram_boot_only` 的任何既有逻辑。

## 测试 `tests/test_device_queue.py` 要求（纯主机，绝不碰 USB/fastboot/UDP 5140）

首行 docstring 写明能抓到的缺陷类别（按仓库惯例可带 `# SPDX-License-Identifier: BSD-2-Clause-Patent`）。测试至少覆盖：
1. **schema 严格拒绝矩阵**（用假 `run_subprocess` 断言 `mock.call_count == 0`）：
   - 未知键（如多传 `"cmd": "flash boot"`、`"args": [...]`、`"fastboot": ...`）→ `rejected`；
   - `kind` 为 `"flash"`、`"erase"`、`"reboot"`、`"ssh"`、`"overlay"` 等任何非 `state`/`ram-boot` → `rejected`；
   - `job_id` 非法（含 `..`、路径分隔符、大写、超长 >64、空串）或文件名 stem 与 JSON `id` 不一致 → `rejected`；
   - `observe_s` 为 `0`、`301`、`True`（bool）、浮点 `1.5`、字符串 → `rejected`；
   - `expected_sha256` 格式错或**真实文件 sha256 不匹配**（在临时 `<fake_root>/artifacts/` 里造一个小假 `.img` 文件即可，因为假 runner 根本不会读它启动！）→ `rejected` 且子进程未被调用；
   - 镜像路径逃逸：`image` 指向 `<root>/artifacts/` 之外（含 `../` 和指向外部文件的符号链接——在临时目录内创建 symlink 测试）→ `rejected` 且不调用子进程；
   - 正常合法 `ram-boot` 与 `state` 生成精确正确的子进程 argv：断言 argv 不含 `flash`/`erase`/`--config`/`--device-lock`，ram-boot argv 含 `--image <绝对路径>` 和 `--observe <值>`，子进程数组第 3 个元素（`[python, device_script, ...]` 索引 2）是 `"ram-boot"` 或 `"state"`。
2. **认领原子性与防重放**：预创建 outbox 已有 `<job_id>.json` 结果时同名 inbox 任务**不再执行**且不覆盖旧 outbox 内容；运行完任务文件从 `inbox`/`running` 移入 `done/`，`running/` 为空；worker 启动时预置一个残留的 `running/<id>.json` → 标为中断错误写 outbox、**不执行**、移到 `done/`。
3. **并发与停止边界**：`runner.lock` 已被另一个 `exclusive_file_lock` 持有时启动第二个 `run_queue` → 立即返回非零且不消费 inbox；预置 `STOP` 文件时一任务不跑即退出 rc=0 且摘要 `"stopped_by_file": true`；`--once` 在 inbox 空时立即退出；`--max-jobs` 达上限停止（比如 inbox 放 5 个任务、`max_jobs=2` → 恰好消费 2 个，其余 3 个仍留 `inbox/` 未动）。
4. **CLI 与锁策略集成**：`tools/device` 加载模块测试 `build_parser` 解析 `queue-run --queue-dir ...` 成功且默认值正确；`_device_needs_lock` 对 `queue-run` 为 `False` 而对 `ram-boot` 仍为 `True`；参数超范围（如 `--max-jobs 0` 或 `999`）CLI 子进程（只跑 `--help` 或错误参数解析阶段，不触设备）返回非零。
5. **真实 `subprocess.run` 非 USB 路径**（通过注入或 mock `repo_root` 指向临时 fixture 目录，fixture 里 `tools/device` 写一个你自建的 Python 小脚本模拟打印 JSON/睡眠超时/返回 rc=1）：验证真实子进程 stdout JSON 解析、rc!=0 记 `status="error"`、`TimeoutExpired` 记 `status="timeout"`。确认测试结束后无任何残留子进程。
6. **Mutation 负例 ≥4 项**（在 `tempfile.TemporaryDirectory` 复制 `device_queue.py` 做唯一锚点替换 `assert src.count(old) == 1`，子进程只用 `/usr/bin/python3` 跑**非 mutation 测试类/方法**防递归——例如把纯验证/纯 argv 构造函数放到可独立测的类里，或子进程指定 `-k` 精确非 mutation 测试名；断言变异模块导入成功（python 编译 rc=0）且目标单测运行 rc!=0）。建议变异：去掉 `expected_sha256` 比对、允许 `image` 逃逸出 `artifacts`、去掉未知键白名单检查、去掉防重放检查导致同一 job 执行两次。报告真实 mutation 数与命中情况。

## 门禁与交付纪律

- **WorkBuddy 环境避坑（必须照做）**：WorkBuddy 默认 `python3` 是内置 3.13（缺 `cryptography`）且 `PYTHONPATH` 注入的 `sitecustomize` 会把 `unlink` 变 trash 报错。所有运行 python 测试 / `./tools/check` 的命令一律加干净环境前缀：
  `env -i PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin HOME=/home/zengfan TMPDIR=/tmp LANG=C.UTF-8 LC_ALL=C.UTF-8 <命令...>`（python 单测用 `env -i ... /usr/bin/python3 -m unittest -v ...`）。**WorkBuddy Bash 没有 `workdir` 参数**：每条 shell 命令都以 `cd /home/zengfan/文档/默认项目/k20pro/worktrees/T-FW-08 && ` 开头；read/edit/write 用该 worktree 绝对路径。
- **严禁触碰手机与真实 fastboot**：不运行真实 `tools/device state`（测试也不要跑真实 state 子进程，因为 state 会探测 USB）、`tools/device ram-boot`、fastboot、adb，不绑定 UDP 5140。测试全部走假 `run_subprocess` 或临时 fixture 脚本。
- 只允许 2 个新文件（`tools/lib/device_queue.py`、`tests/test_device_queue.py`）和 `tools/device` 一个修改文件（恰好 3 个文件出现在 `git diff --name-status main...HEAD`）。不改任何其它文件（含任务卡状态行、`TASKS.md`、`STATUS.md`、`test_device_lock.py`、`test_device_ops.py` 等）。新文件先 `git add` 再跑 `./tools/check`。
- 验证（干净环境下）：`python3 -m unittest -v tests.test_device_queue tests.test_device_lock tests.test_device_ops tests.test_device_tool` 全过；`python3 tools/tasks validate`（或 `--check-board`）通过；`python3 tools/evidence --check` 通过；`./tools/check` 全绿（退出码必须确认为 0，禁止用 `| tail` 掩盖返回码——用 `./tools/check > /tmp/tfw08-check.log 2>&1` 再检查 rc）。
- **证据目录**：`/home/zengfan/文档/默认项目/k20pro/调试记录/2026-12-31-device-queue-runner/`（`README.md`、`结论.md`、脱敏 `commands.txt`、`logs/` 含 unittest/check/mutation 输出；若写 `evidence.json`：`date`=`"2026-12-31"`、`topic`=`"device-queue-runner"`、不含 `/home/` 绝对路径，并在主仓用干净环境跑 `python3 tools/evidence --check --evidence-dir /home/zengfan/文档/默认项目/k20pro/调试记录` 确认无新增 warning）。
- 本地 commit 到 `feat/T-FW-08`（提交说明 `tools: add allowlisted ram-boot queue runner to device tool` ≤80 字符，正文写动机、参考、验证命令与真实结果、未测项），**不 push、不合并 `main`**；提交后 `git status --porcelain` 干净。
- 最终回复只输出固定格式：
  - 任务：`T-FW-08`
  - 结果：完成 / 阻塞 / 失败
  - 提交：commit sha 与分支名
  - 验证：单测数（含非 USB 真实子进程测试与 ≥4 mutation 结果）、`./tools/check` 测试数与真实退出码、白名单文件核对结果
  - 证据/产物：文件清单与证据目录路径
  - 未测/遗留：未在真机跑过 queue-run（L5 待主控在用户宿主机执行验证）、未合并 main/未 push
