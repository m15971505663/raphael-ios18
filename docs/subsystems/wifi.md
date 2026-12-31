# wifi 子系统

> 该子系统尚未建立 `kernel/subsystems/wifi/manifest.toml`（后续里程碑规划项）；以下状态 `todo` 与职责来自原 `docs/SUBSYSTEMS.md` 总表。

## 职责、依赖与下一步（自原 `docs/SUBSYSTEMS.md` 总表迁移）

- **状态（原总表）**：todo
- **关键模块/职责**：WCN3990 SNOC/QMI + mainline cfg80211/mac80211 + wpa_supplicant（受控 LinuxKPI/兼容层，ADR-0005）、wifi-core、Apple80211 桥
- **依赖**：platform, usb
- **已归档证据**：—
- **下一步**：M3：2.4G 扫描/关联/DHCP；后续 5G/WPA3

## 跨模块与里程碑进展记录

- 相关里程碑任务卡索引见 [`docs/TASKS.md`](../TASKS.md) 与 `docs/tasks/`；涉及本领域的 T-M1/T-M2 详细实现说明与 RAM 重试记录原样归档在 [`history-notes.md`](history-notes.md)（可用 `wifi` 或相关任务 ID 检索），完整历史状态见 [`docs/archive/status-2026-12.md`](../archive/status-2026-12.md)。

## 原总表行原文

```text
| `wifi` | todo | WCN3990 SNOC/QMI + mainline cfg80211/mac80211 + wpa_supplicant（受控 LinuxKPI/兼容层，ADR-0005）、wifi-core、Apple80211 桥 | platform, usb | — | M3：2.4G 扫描/关联/DHCP；后续 5G/WPA3 |
```
