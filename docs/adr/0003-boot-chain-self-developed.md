# ADR-0003: 引导链全部自研重写

- 状态：已采纳（2026-12-28，用户决定）
- 对应：`docs/ARCHITECTURE.md` ADR-012

## 背景

原讨论选项为“复用并固定上游 Aloha UEFI/UniXNU/DarwinBoot”或“全部自研重写”。用户选择全部自研重写，同时参考 `onepluspad-2pro-macos` 的 `boot/` 分层（stage0、UEFI、菜单、DarwinLoader/DarwinBoot、ADT、打包）方法。

## 决策

- 新仓 `boot/` 自研实现完整引导链组件：
  - `boot/stage0/`（ABL 装载的早期入口/启动选择）
  - `boot/uefi/`（自研 SM8150 UEFI 环境：存储/FAT/显示/按键/基础运行时）
  - `boot/menu/`（自研启动菜单与配置）
  - `boot/darwin/`（自研 DarwinLoader/DarwinBoot：内存表、启动参数、设备树/ADT 交接、信任缓存传递如需）
  - `boot/adt/`（由 `boards/raphael/board.toml` + Apple D22AP 模板生成 ADT）
  - `boot/pack/`（Android boot v2 镜像打包）
- 不使用上游 Aloha UEFI / UniXNU / DarwinBoot 代码；只可参考公开文档/规范与 `onepluspad` 的接口设计思路；导入任何第三方代码须按来源规则记录 `Origin`/许可。
- ABL 仍为原厂（不改）；镜像仍须满足 raphael ABL 的 Android boot 头/AVB 尾部约束（通过 `board.toml`/pack 测试验证）。

## 后果

- 工作量和风险显著增加（UEFI 环境、FAT/存储驱动、菜单、Darwin 交接均需自研并逐层验证）。
- M0/M1 需先做最小链路 spike：boot v2 镜像 → 自研 stage0 → 最小 UEFI/loader → 内核日志；再逐层补齐菜单/显示/存储/回退。
- 不再依赖上游引导仓库的 commit pin；`pins/boot.toml` 改为记录自研组件的测试基线/参考规范与 Apple 输入（ADT 模板等）。
