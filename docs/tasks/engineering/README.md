# 工程基础设施任务说明（engineering）

本目录预留给 `T-FW-*` 工程任务卡（`T-FW-03` / `T-FW-04` / `T-FW-05` 等）。只有文件名匹配 `T-<大写ID段>.md`（如 `T-FW-05.md`）的文件才会被 `tools/tasks` 当作任务卡解析；本 `README.md` 仅作目录说明，不会被误解析。

## T-FW-05 执行报告摘要（本分支产出）

- **任务**：T-FW-05 — 拆分 `TASKS.md`/`STATUS.md`/`SUBSYSTEMS.md`、任务卡机器可读唯一来源、最小上下文开场模板、Gate 规则收口与 ADR 编号修正。
- **结果**：完成（主机侧文档与工具改动，未接触真机、未写闪存、未 push）。
- **分支 / 工作区**：`feat/T-FW-05`（独立 worktree `../worktrees/T-FW-05`），由主控验收合并到 `main`；`T-FW-03`/`T-FW-04` 合并后由主控把各自 `T-FW-*.md` 任务卡放入本目录并运行 `tools/tasks generate`。
- **迁移统计**：
  - 65 张真实任务卡拆至 `docs/tasks/{M0,M1,M2}/T-*.md`；`### T-M1-待决/风险登记` 完整迁入 `docs/tasks/M1/RISKS.md`；M0/M1/M2 总表与 Gate 勾选清单分别迁入各里程碑 `README.md`（M2 的 2026-12-29 串行/离线约定标注为历史原文）。
  - 原 373,515 B `docs/STATUS.md` 逐字节复制到 `docs/archive/status-2026-12.md`；新 `docs/STATUS.md` 精简为一屏（≤30 行，单行 <600 字符）。
  - 原 `docs/SUBSYSTEMS.md` 14 行子系统总表逐行迁入 `docs/subsystems/<name>.md`（7 个 manifest 子系统 + 7 个规划子系统）；全部非表格说明/重试记录原样保留在 `docs/subsystems/history-notes.md`；新 `docs/SUBSYSTEMS.md` 含 `GENERATED:SUBSYSTEMS` 标记块（当前 7 行 `porting` 与 manifest 一致，兼容合并前旧版 `tools/evidence --check-subsystems` 与 T-FW-04 合并后的生成器）。
- **工具与看板**：`tools/lib/tasks_board.py` + 可执行 `tools/tasks`（`generate`/`validate [--check-board]`/`list [--active] [--json]`）；生成 `docs/TASKS.md` 约 12 KB（<20 KB）。
- **文档收口**：`AGENTS.md`、本 skill 与 `docs/TASKS.md` 采用最小上下文开场模板（必读 `AGENTS.md` + 自己的任务卡，其余按需选读）；`ARCHITECTURE.md` §10 Gate 与并行规则、§7.3 `AGENTS.md` 验证分层表述一致化；`ARCHITECTURE.md` §12 ADR 表改为与 `docs/adr/0001`～`0009` 严格对应的 `ADR-0001`～`ADR-0009`（额外工程原则列为非 ADR 索引），并修正 boot pack v0/v2、`tools/release` 仅 `plan`/`validate-manifest`（assembly 未实现）、`pins/xnu.toml` pin 路径及目录树说明。
- **合并后收口提示（给主控 / T-FW-06）**：
  1. 若 T-FW-04 已先合入（提供 `tools/evidence --write-subsystems-md` 与标记块内精确格式），合并本分支后运行一次该命令刷新 `docs/SUBSYSTEMS.md` 标记块；若本分支先合入，旧版 `tools/evidence --check-subsystems` 已验证无 mismatch。
  2. `tools/tasks` 的 `validate`/`generate` 不自动接入 `tools/check`（本任务白名单禁改 `tools/check`）；主控合并 `T-FW-03`/`04` 后可另行立项决定是否挂入 L0。
  3. 合并后运行 `python3 tools/tasks generate` 与 `python3 tools/tasks validate --check-board`，再跑 `./tools/check`。
