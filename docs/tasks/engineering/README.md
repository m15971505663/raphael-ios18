# 工程框架优化任务说明（engineering）

本目录存放工程框架优化任务卡 `T-FW-*.md`（文件名匹配 `T-*.md` 即被 `tools/tasks` 解析；本 `README.md` 仅作说明，不作为任务卡）。

当前任务卡（全部已在阶段 0+1 收口验收）：
- [T-FW-01](T-FW-01.md)：测试门禁并行化与 Schema 校验去重（`610c4fc`）
- [T-FW-02](T-FW-02.md)：设备全局文件锁、worktree 私有输入共享与缓存并发锁（`f40a6a9`）
- [T-FW-03](T-FW-03.md)：`tools/device ram-boot --observe` 早期观测收编（实现 `f09e195`）
- [T-FW-04](T-FW-04.md)：`tools/evidence` 修复与 CI `--check` 接线（`70ad447`）
- [T-FW-05](T-FW-05.md)：任务/状态/子系统文档拆分与并行规则收口（实现 `b08b59f`）

主控收口合并要求：任务卡状态变更只改本目录源文件，然后运行 `python3 tools/tasks generate` 重新生成 `docs/TASKS.md`，运行 `python3 tools/evidence --write-subsystems-md` 刷新 `docs/SUBSYSTEMS.md` 标记块。
