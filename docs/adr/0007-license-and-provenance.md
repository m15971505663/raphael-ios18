# ADR-0007: 许可证与来源规则

- 状态：已采纳（2026-12-28）
- 对应：`docs/ARCHITECTURE.md` ADR-016

## 决策

- 项目自身使用 **BSD-2-Clause-Patent**（根目录 `LICENSE`）；新文件带 SPDX 标识或同目录 `.license`。
- 导入第三方代码必须保留原作者/许可/提交，记录 `Origin:`/`ORIGIN.toml`；本地修改分提交；上游导入树用 `ORIGIN.toml` + `tools/upstream-diff` 管理。
- 不提交/分发 Apple IPSW/rootfs/ADT/私有头、固件/NV/校准、设备序列号/MAC、SSH 密钥/口令、备份或会话日志；本机私有输入只放 `inputs/` 与 gitignored `*.lock.toml`。
- 预编译二进制（GPU 后端、dylib、工具）必须可溯源或从源码构建，否则不得进入发布。
- 仅自有设备、合法来源固件；不做默认地域 IP 屏蔽（geoblock 不进新内核默认路径）。

## 后果

- 任何引用参考项目代码的提交需 carry 许可/来源说明与 `NOTICE`；无法证明来源/许可的内容不合并。
- 安全边界与发布可见性更清晰；发布产物分为可公开源码/工具与本地私有 Apple 产物。
