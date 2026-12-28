# ADR-0002: 最小 XNU 树内补丁 + 外部驱动模块 + 可移植协议层

- 状态：已采纳（2026-12-28）；外部模块链接需在 M0 spike 验证
- 对应：`docs/ARCHITECTURE.md` ADR-002/003/004

## 背景

参考 `onepluspad-2pro-macos` 的模块化驱动/每模块 host tests/`xnu-tree` 提交式补丁工作流；避免旧式数百个扁平行号补丁、`stage-*.sh` 与巨型单文件驱动。

## 决策

- XNU 改动以 `tools/xnu-tree` 管理：pin 的 `xnu-11215.81.4` + `darwin-xnu-build` 固定基线 → Git 提交 → 导出子系统补丁系列；失败即中止。
- 树内只保留通用适配、必要 hook 与“链接外部驱动对象”的稳定 hook；业务驱动放 `drivers/{common,soc/sm8150,board/raphael}`，每模块含 `module.json`、源码、README、tests。
- 纯协议/策略逻辑放 `drivers/protocol/`（wifi-core、hci-core、power-policy、touch-core 等），Linux 主机秒级测试；胶水薄。
- 模块间只通过公开头文件/`drivers/common/include/` 交互；依赖由 `module.json` 声明并校验。

## 验证门禁

- M0 必须完成最小外部模块（如 hello/日志模块）的编译、链接与启动可见性 spike。
- 若 spike 证明该链接路径不可行，再单独立 ADR 选择替代（仍坚持按子系统组织与主机测试）。

## 后果

- 驱动可独立测试/演进，树内补丁大幅减少。
- 需要自研模块构建/链接工具与 ABI 校验；M0 先验证该风险。
