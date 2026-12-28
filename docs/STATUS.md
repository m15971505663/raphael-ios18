# 当前状态

> 更新时间：2026-12-28
> 阶段：**M0 工程底座**

## 已完成

- 建立全新干净仓库 `raphael-ios18/`（不依赖旧仓代码/补丁/rootfs 产物）。
- 架构方案：`docs/ARCHITECTURE.md`。
- 开发入口：`AGENTS.md`。
- 许可证：BSD-2-Clause-Patent（`LICENSE`）；初始基线已提交并推送至私有远端 `origin/main`。

## 待办（M0）

- [ ] `boards/raphael/board.toml` 最小 schema（身份/内存/分区/面板/触控/PMIC/WiFi/BT，含来源引用）。
- [ ] `pins/*.toml`：XNU `xnu-11215.81.4`、darwin-xnu-build、Aloha UEFI/UniXNU/DarwinBoot、Linux 参考、工具链。
- [ ] `tools/check`（schema/禁项/SPDX/敏感内容/依赖/启动参数校验）+ `tests/`。
- [ ] `tools/xnu-tree` sync/verify/export 原型 + 主机测试。
- [ ] `pins/` 下载校验工具 `tools/fetch-inputs`。
- [ ] `tools/build` preflight + runtime 最小骨架；`.github/workflows/host.yml`。
- [ ] macOS CI：vanilla XNU 编译 + 最小外部模块链接 hook → `kernel-manifest.json`。
- [ ] `boot/adt`、`boot/pack` 最小生成/校验/打包 + 测试。

## 私有输入准备（仓库外/`inputs/`）

- [ ] iOS 18.7.8 IPSW 与 SHA256。
- [ ] Apple D22AP ADT 模板来源。
- [ ] Wi-Fi/ADSP/BT/GPU 等固件盘点与哈希（本机已有 `../备份/wifi-fw-raphael`、`../备份/adsp-fw-raphael`、`../备份/raphael-backup-20261225-234843`）。
- [ ] 备份 `MANIFEST.sha256` 校验、当前设备状态与回退镜像记录。

## 已知限制/决定

- 旧仓代码、补丁、脚本、rootfs 覆盖、产物不复用。
- 5G WCN3990 闭源固件与真关机问题不在 M0 范围，后续按根因流程登记/排查。
