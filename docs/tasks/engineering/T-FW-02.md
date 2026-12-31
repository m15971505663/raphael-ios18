# T-FW-02 — 设备全局文件锁、worktree 私有输入共享与缓存并发锁

- **状态**：done（验收实现 commit `f40a6a9bb2ef4d0153825381f67724da9241f7aa`，已推送 `origin/main`）
- **依赖**：T-FW-01（Wave 1 串行基础后执行）
- **目标**：为放开 worktree 多会话并行提供物理互斥与输入隔离前提：设备串行靠 `flock` 强制、worktree 只读共享私有输入、共享上游缓存并发安全。
- **范围**：`tools/lib/file_lock.py`（新增）、`tools/device`（入口分发层加锁）、`tools/lib/worktree.py` 与 `tools/worktree`（新增）、`tools/inputs`、`tools/fetch-inputs`、`tools/xnu-tree`、`kernel/setup/10-stage-hfs-source.py`、`AGENTS.md` 与 `TASKS.md` 并行规则、对应测试。
- **验收**：`tools/device` 触机命令在全局锁 `/tmp/raphael-device.lock` 内串行，dry-run/local/`state` 不占锁；`tools/worktree add/check/remove` 后 worktree `git status` 干净、私有输入 lock 全量 sha256 校验通过、拒绝强删脏目录与未合并分支；并发下载与共享 bare cache 无 `.part` 互踩。
- **证据**：实现 commit `f40a6a9`；`./tools/check` 788 tests（63 模块）全过（34.057s）；远端 `host.yml` run `52898973628` 与 `recovery` run `52898973546` 成功；真实 `tools/worktree add` 创建 T-FW-03/04/05 worktree 并 `check` 65 项、全量 `tools/inputs` 65 项 sha256 全过；证据 `调试记录/2026-12-31-fw-parallel-foundation/`。
- **未测/遗留**：`xnu-tree` 共享缓存并发在本地 fixture 验证；`kernel/setup` 触发的 macOS `kernel.yml` CI run `52898973525` 在推送后由 GitHub runner 执行。
