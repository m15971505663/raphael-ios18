# T-FW-01 — 测试门禁并行化与 Schema 校验去重

- **状态**：done（验收实现 commit `610c4fce8d736ba53115540ee266952961ecffe3`，已推送 `origin/main`）
- **依赖**：无（Wave 1 首个任务）
- **目标**：在完全不减少测试与断言的前提下，消除 `validate_board` 每次调用重复解析 pin TOML 的热点，并把 `tools/check` 的 Python 单测改为按模块进程隔离并行执行。
- **范围**：`tools/check`、`tools/lib/test_runner.py`（新增）、`tests/test_check_runner.py`（新增）、`tests/test_board.py`（新增缓存作用域测试）。不改内核补丁与镜像输入。
- **验收**：`./tools/check` 全绿且执行测试总数与 `loadTestsFromName` 预扫描一致；并行 worker 间环境变量与 `TMPDIR` 互不泄漏；超时子进程整组回收。
- **证据**：实现 commit `610c4fc`；`validate_board` 的 `tomllib.loads` 从 528 次降至 3 次（0.210s→0.0106s）；`./tools/check` 从 760 tests / 340.6s 降至 769 tests / 约 35s（60 模块全绿）；远端 `host.yml` run `52897800322` 成功；证据目录 `调试记录/2026-12-31-fw-parallel-foundation/`。
- **未测/遗留**：无真机涉及项。
