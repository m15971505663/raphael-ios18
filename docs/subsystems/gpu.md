# gpu 子系统

> 该子系统尚未建立 `kernel/subsystems/gpu/manifest.toml`（后续里程碑规划项）；以下状态 `todo` 与职责来自原 `docs/SUBSYSTEMS.md` 总表。

## 职责、依赖与下一步（自原 `docs/SUBSYSTEMS.md` 总表迁移）

- **状态（原总表）**：todo
- **关键模块/职责**：Adreno 640 GMU/HFI/zap/CP、SMMU、GPU ABI + 自研 TurnipMetal 式用户态（driver/backend/compiler，ADR-0004）
- **依赖**：platform, display
- **已归档证据**：—
- **下一步**：M3：GPU 驱动 + 自研用户态逐层点亮

## 跨模块与里程碑进展记录

- 相关里程碑任务卡索引见 [`docs/TASKS.md`](../TASKS.md) 与 `docs/tasks/`；涉及本领域的 T-M1/T-M2 详细实现说明与 RAM 重试记录原样归档在 [`history-notes.md`](history-notes.md)（可用 `gpu` 或相关任务 ID 检索），完整历史状态见 [`docs/archive/status-2026-12.md`](../archive/status-2026-12.md)。

## 原总表行原文

```text
| `gpu` | todo | Adreno 640 GMU/HFI/zap/CP、SMMU、GPU ABI + 自研 TurnipMetal 式用户态（driver/backend/compiler，ADR-0004） | platform, display | — | M3：GPU 驱动 + 自研用户态逐层点亮 |
```
