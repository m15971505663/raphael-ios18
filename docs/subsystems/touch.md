# touch 子系统

> 状态与构建/启动参数真相：`kernel/subsystems/touch/manifest.toml`（当前 `status = "porting"`）；汇总状态表由 `docs/SUBSYSTEMS.md` 的生成块给出。

## 职责、依赖与下一步（自原 `docs/SUBSYSTEMS.md` 总表迁移）

- **状态（原总表）**：porting
- **关键模块/职责**：GT9886 I2C/坐标/按键；可移植核心 `protocol/touch-core`（GT9886 `goodix,gt9889` cfg-bin 解析、784 B normandy 配置校验/校验和、版本块、触摸事件帧/触摸点状态/边界、坐标缩放、按键映射，T-M2-07）；GENI I2C/GPIO pinctrl/reset/IRQ/私有 cfg+fw 加载与 XNU input 胶水后续
- **依赖**：platform
- **已归档证据**：主机测试：`protocol/touch-core`（`touch_core_host` + `tests/test_touch_core.py` 30 项含 14 个 mutation，实现完成待主控验收）；`board.toml [touch]` 来源化 I2C 总线/时钟/IRQ、GPIO、pinctrl、复位/上电/断电时序与面板限制（pinned mainline sm8150/i2c-qcom-geni + raphael-dts overlay/pinctrl/vendor GT9886 驱动）；无真机触控证据
- **下一步**：M2：实现 GENI I2C + GPIO pinctrl/reset/电源 + IRQ + 私有 cfg/fw 加载内核胶水，并在 T-M2-16 前用真机确认 sensor id/方向、坐标边界与按键映射

## 跨模块与里程碑进展记录

- 相关里程碑任务卡索引见 [`docs/TASKS.md`](../TASKS.md) 与 `docs/tasks/`；涉及本领域的 T-M1/T-M2 详细实现说明与 RAM 重试记录原样归档在 [`history-notes.md`](history-notes.md)（可用 `touch` 或相关任务 ID 检索），完整历史状态见 [`docs/archive/status-2026-12.md`](../archive/status-2026-12.md)。

## 原总表行原文

```text
| `touch` | porting | GT9886 I2C/坐标/按键；可移植核心 `protocol/touch-core`（GT9886 `goodix,gt9889` cfg-bin 解析、784 B normandy 配置校验/校验和、版本块、触摸事件帧/触摸点状态/边界、坐标缩放、按键映射，T-M2-07）；GENI I2C/GPIO pinctrl/reset/IRQ/私有 cfg+fw 加载与 XNU input 胶水后续 | platform | 主机测试：`protocol/touch-core`（`touch_core_host` + `tests/test_touch_core.py` 30 项含 14 个 mutation，实现完成待主控验收）；`board.toml [touch]` 来源化 I2C 总线/时钟/IRQ、GPIO、pinctrl、复位/上电/断电时序与面板限制（pinned mainline sm8150/i2c-qcom-geni + raphael-dts overlay/pinctrl/vendor GT9886 驱动）；无真机触控证据 | M2：实现 GENI I2C + GPIO pinctrl/reset/电源 + IRQ + 私有 cfg/fw 加载内核胶水，并在 T-M2-16 前用真机确认 sensor id/方向、坐标边界与按键映射 |
```
