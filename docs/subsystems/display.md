# display 子系统

> 状态与构建/启动参数真相：`kernel/subsystems/display/manifest.toml`（当前 `status = "porting"`）；汇总状态表由 `docs/SUBSYSTEMS.md` 的生成块给出。

## 职责、依赖与下一步（自原 `docs/SUBSYSTEMS.md` 总表迁移）

- **状态（原总表）**：porting
- **关键模块/职责**：AMOLED DSI/MDP、时序/亮度、scanout/缩放；可移植核心 `protocol/display-panel`（DSI DCS 0x51/0x11/0x29/0x28/0x10 命令/序列数据模型、panel facts 校验、MDP scanout 分辨率/格式/32-pixel 行对齐/刷新/时序校验，T-M2-06）；DSI/MDP MMIO、背光与内核胶水后续
- **依赖**：platform
- **已归档证据**：主机测试：`protocol/display-panel`（`display_panel_host` + `tests/test_display_panel.py` 23 项含 mutation，实现完成待主控验收）；`board.toml [display]` 来源化 timing/brightness/TE 事实（pinned raphael-dts + mainline DSI/MDP）；无真机点亮证据
- **下一步**：M2：按 `board.toml [display]`/facts 实现 DSI/MDP/背光内核胶水并在 T-M2-16 前用真机确认面板 ID/完整 init payload/亮度曲线与扫描输出

## 跨模块与里程碑进展记录

- 相关里程碑任务卡索引见 [`docs/TASKS.md`](../TASKS.md) 与 `docs/tasks/`；涉及本领域的 T-M1/T-M2 详细实现说明与 RAM 重试记录原样归档在 [`history-notes.md`](history-notes.md)（可用 `display` 或相关任务 ID 检索），完整历史状态见 [`docs/archive/status-2026-12.md`](../archive/status-2026-12.md)。

## 原总表行原文

```text
| `display` | porting | AMOLED DSI/MDP、时序/亮度、scanout/缩放；可移植核心 `protocol/display-panel`（DSI DCS 0x51/0x11/0x29/0x28/0x10 命令/序列数据模型、panel facts 校验、MDP scanout 分辨率/格式/32-pixel 行对齐/刷新/时序校验，T-M2-06）；DSI/MDP MMIO、背光与内核胶水后续 | platform | 主机测试：`protocol/display-panel`（`display_panel_host` + `tests/test_display_panel.py` 23 项含 mutation，实现完成待主控验收）；`board.toml [display]` 来源化 timing/brightness/TE 事实（pinned raphael-dts + mainline DSI/MDP）；无真机点亮证据 | M2：按 `board.toml [display]`/facts 实现 DSI/MDP/背光内核胶水并在 T-M2-16 前用真机确认面板 ID/完整 init payload/亮度曲线与扫描输出 |
```
