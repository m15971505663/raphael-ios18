# usb 子系统

> 状态与构建/启动参数真相：`kernel/subsystems/usb/manifest.toml`（当前 `status = "porting"`）；汇总状态表由 `docs/SUBSYSTEMS.md` 的生成块给出。

## 职责、依赖与下一步（自原 `docs/SUBSYSTEMS.md` 总表迁移）

- **状态（原总表）**：porting
- **关键模块/职责**：SM8150/raphael USB 最小核心+T-M1-26 真机胶水+T-M2-17 `ue0` ifnet 桥 `soc/sm8150/usb`（DWC3 device 初始化/六 GCC 时钟/EP0 与端点 DEPCFG 编码、CDC-ECM 描述符/状态/通知/过滤/ZLP 帧、内核日志 UDP 5140 Ethernet+IPv4+UDP 帧构建/解析、HS PHY femto-v2 序列、DWC3 事件/TRB/EP0/ECM 传输引擎、GDSC/复位/DMA/CXO/log sink 胶水、XNU `raphael_kernel_usb_start()` 绑定与 `/chosen` 运行时 MAC 注入、可移植 `sm8150_usb_ifnet` 帧校验/8 帧有界 TX 队列/背压/xfer 状态映射与 XNU `sm8150_usb_ifnet_xnu` ifnet/dlil/mbuf 胶水 `ue0` 注册/MTU 1500/运行时 lladdr/RX `ifnet_input`/TX 共享 bulk IN/additive `sm8150_usb_glue_set_rx_callback`/`sm8150_usb_glue_tx_ecm` 包装）；GIC SPI 133/PHY 供电轨/Type-C extcon 后续；recovery SSH 契约见 ADR-0009/T-M2-01（`boot/recovery/README.md`；需 T-M2-10 用户态工具链与 T-M2-03/05/13/14 注入）
- **依赖**：platform
- **已归档证据**：主机测试：`soc/sm8150/usb`（`sm8150_usb_host`/`sm8150_usb_phy_host`/`sm8150_usb_xfer_host`/`sm8150_usb_glue_host`/`sm8150_usb_ifnet_host` + `tests/test_usb_driver.py` 12 项含 18 个 mutation + `tests/test_usb_glue.py` 含 schema 负例/MAC 注入/PHY-xfer-glue mutation 与 log/ifnet 共存 + `tests/test_usb_ifnet.py` 7 项含 XNU KPI 合成头 mock 运行与 12 个 source mutation）；`pins/xnu.toml [usb_ifnet]` 30 个行号引用已按 pinned commit 核验；`tools/xnu-tree verify` 5 patches；kernel CI run `52469188788` 成功（`kernel.macho` sha256 `8fc928b0…`，`sm8150_usb` 5 源对象/marker 命中，5 patches `patch_tree_sha256=08d7dda1…`，manifest validate OK）；T-M2-17 kernel CI run `52516472585` 成功（`kernel.macho` sha256 `9163d40b…`，`sm8150_usb` 7 源对象含 ifnet 两源、两个 marker 命中，5 patches `patch_tree_sha256=08d7dda1…`，manifest validate OK）；T-M1-30 已将 USB/kernel-log sink 提前到 `bsd_init` root mount 前（阶段标记 pre-root-mount/root mounted、幂等/失败清理与 XNU glue mock host test）；尚无真机枚举/UDP 5140/ue0 IPv4/DHCP/SSH 证据
- **下一步**：T-M2-01/02：按 ADR-0009 实现 recovery 载荷；T-M2-16：真机验证 `ue0` IPv4/默认路由/DNS/socket/SSH（当前 T-M2-17 已补内核桥，无用户态载荷）；T-M1-16：补 `usb_peer_mac` 到私有 lock、验证 PHY 供电轨/GDSC/clock/ADT `/chosen` 属性真机路径，采集真机 USB 枚举与 UDP 5140 日志证据

## 跨模块与里程碑进展记录

- 相关里程碑任务卡索引见 [`docs/TASKS.md`](../TASKS.md) 与 `docs/tasks/`；涉及本领域的 T-M1/T-M2 详细实现说明与 RAM 重试记录原样归档在 [`history-notes.md`](history-notes.md)（可用 `usb` 或相关任务 ID 检索），完整历史状态见 [`docs/archive/status-2026-12.md`](../archive/status-2026-12.md)。

## 原总表行原文

```text
| `usb` | porting | SM8150/raphael USB 最小核心+T-M1-26 真机胶水+T-M2-17 `ue0` ifnet 桥 `soc/sm8150/usb`（DWC3 device 初始化/六 GCC 时钟/EP0 与端点 DEPCFG 编码、CDC-ECM 描述符/状态/通知/过滤/ZLP 帧、内核日志 UDP 5140 Ethernet+IPv4+UDP 帧构建/解析、HS PHY femto-v2 序列、DWC3 事件/TRB/EP0/ECM 传输引擎、GDSC/复位/DMA/CXO/log sink 胶水、XNU `raphael_kernel_usb_start()` 绑定与 `/chosen` 运行时 MAC 注入、可移植 `sm8150_usb_ifnet` 帧校验/8 帧有界 TX 队列/背压/xfer 状态映射与 XNU `sm8150_usb_ifnet_xnu` ifnet/dlil/mbuf 胶水 `ue0` 注册/MTU 1500/运行时 lladdr/RX `ifnet_input`/TX 共享 bulk IN/additive `sm8150_usb_glue_set_rx_callback`/`sm8150_usb_glue_tx_ecm` 包装）；GIC SPI 133/PHY 供电轨/Type-C extcon 后续；recovery SSH 契约见 ADR-0009/T-M2-01（`boot/recovery/README.md`；需 T-M2-10 用户态工具链与 T-M2-03/05/13/14 注入） | platform | 主机测试：`soc/sm8150/usb`（`sm8150_usb_host`/`sm8150_usb_phy_host`/`sm8150_usb_xfer_host`/`sm8150_usb_glue_host`/`sm8150_usb_ifnet_host` + `tests/test_usb_driver.py` 12 项含 18 个 mutation + `tests/test_usb_glue.py` 含 schema 负例/MAC 注入/PHY-xfer-glue mutation 与 log/ifnet 共存 + `tests/test_usb_ifnet.py` 7 项含 XNU KPI 合成头 mock 运行与 12 个 source mutation）；`pins/xnu.toml [usb_ifnet]` 30 个行号引用已按 pinned commit 核验；`tools/xnu-tree verify` 5 patches；kernel CI run `52469188788` 成功（`kernel.macho` sha256 `8fc928b0…`，`sm8150_usb` 5 源对象/marker 命中，5 patches `patch_tree_sha256=08d7dda1…`，manifest validate OK）；T-M2-17 kernel CI run `52516472585` 成功（`kernel.macho` sha256 `9163d40b…`，`sm8150_usb` 7 源对象含 ifnet 两源、两个 marker 命中，5 patches `patch_tree_sha256=08d7dda1…`，manifest validate OK）；T-M1-30 已将 USB/kernel-log sink 提前到 `bsd_init` root mount 前（阶段标记 pre-root-mount/root mounted、幂等/失败清理与 XNU glue mock host test）；尚无真机枚举/UDP 5140/ue0 IPv4/DHCP/SSH 证据 | T-M2-01/02：按 ADR-0009 实现 recovery 载荷；T-M2-16：真机验证 `ue0` IPv4/默认路由/DNS/socket/SSH（当前 T-M2-17 已补内核桥，无用户态载荷）；T-M1-16：补 `usb_peer_mac` 到私有 lock、验证 PHY 供电轨/GDSC/clock/ADT `/chosen` 属性真机路径，采集真机 USB 枚举与 UDP 5140 日志证据 |
```
