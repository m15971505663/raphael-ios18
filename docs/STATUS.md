# 当前状态

> 更新时间：2026-12-28
> 阶段：**M0 工程底座**

## 已完成

- 建立全新干净仓库 `raphael-ios18/`（不依赖旧仓代码/补丁/rootfs 产物）。
- 架构方案：`docs/ARCHITECTURE.md`。
- 开发入口：`AGENTS.md`。
- 许可证：BSD-2-Clause-Patent（`LICENSE`）；初始基线已提交并推送至私有远端 `origin/main`。
- `docs/SUBSYSTEMS.md` 初始子系统表。
- `tools/check` 基线门禁 + `tests/test_check.py`：禁止旧仓引用进入代码/配置、禁止 `stage-*.sh`、禁止诊断/临时 boot-arg 进入 `daily`、禁止私钥/硬编码口令、禁止私有输入/产物/固件与 lock 文件入库、TOML/JSON 语法检查。

## 待办（M0）

- [ ] `boards/raphael/board.toml` 最小 schema（身份/内存/分区/面板/触控/PMIC/WiFi/BT，含来源引用）。
- [ ] `pins/*.toml`：XNU `xnu-11215.81.4`、darwin-xnu-build、Aloha UEFI/UniXNU/DarwinBoot、Linux 参考、工具链。
- [x] `tools/check` 基线版本（禁项/敏感内容/启动参数/语法）+ `tests/`；后续随 schema/依赖规则扩展。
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

## 设计线索（来自旧 `tools/device.py` 审查，不复制旧代码）

- 日志输出路径必须绝对化，避免子进程 chdir 后写到错误目录。
- `fastboot boot` 的 `OKAY` 可能出现在 stderr，判定需合并 stdout/stderr 输出。
- 后续实现新 `tools/device` 时应体现以上行为；旧仓代码按重开发前提丢弃。

## 已知限制/决定

- 旧仓代码、补丁、脚本、rootfs 覆盖、产物不复用。
- 5G WCN3990 闭源固件与真关机问题不在 M0 范围，后续按根因流程登记/排查。
- 旧迁移仓 `../UniXNU-raphael-next` 已加 `DEPRECATED.md` 并打 tag `archive-20261228` 归档（该仓本地无 GitHub 远端可用）；旧主仓 `../UniXNU-raphael-iOS18-K20Pro` 保留不动，继续作为手机当前系统/救砖来源直到新系统验收。
- branch 策略：`main` + 短生命周期特性分支，不设长期 `dev` 分支，不做 GitHub 分支保护。
