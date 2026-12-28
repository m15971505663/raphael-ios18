# raphael-ios18

Redmi K20 Pro / K20 Pro 尊享版 / Mi 9T Pro（`raphael`，SM8150）运行 iOS 18.7.8 + Heartwood `xnu-11215.81.4` 的**从零重开发**仓库。

> 旧仓 `../UniXNU-raphael-iOS18-K20Pro` 与旧路线 `../UniXNU-raphael-next` 的代码、补丁、脚本、rootfs 覆盖与产物全部废弃，不作为本仓输入；旧文档中的硬件数字只作为待复核线索。

## 先读

1. [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)：权威架构方案。
2. [`AGENTS.md`](AGENTS.md)：开发规则、命令、设备/安全红线。
3. [`docs/STATUS.md`](docs/STATUS.md)：当前里程碑与待办。
4. [`docs/TASKS.md`](docs/TASKS.md)：任务看板、依赖与 M0 任务卡。

## 当前状态

- 阶段：**M0 工程底座**（目录骨架、架构文档与基线门禁已就位，其余工具链待实现）；项目版本 `0.1.0`（`VERSION`）；任务队列、依赖与 M0 任务卡见 [`docs/TASKS.md`](docs/TASKS.md)。
- 快检：`./tools/check`（静态禁项/敏感内容/配置检查 + 主机单测；`--no-tests` 只跑静态检查）。
- 私有输入校验：`./tools/inputs`（读取 gitignored 的 `boards/raphael/firmware.lock.toml`，校验 `inputs/` 下 IPSW/ADT/固件/备份 manifest；私有输入不入库）。
- 主机环境检查：`./tools/preflight`（ldid/hfsprogs/mtools/QEMU/KVM/Docker/磁盘等；详见 `docs/HOST-SETUP.md`）。
- 目标目录：`boards/`、`pins/`、`boot/`、`kernel/`、`drivers/`、`userland/`、`runtime/`、`image/`、`tools/`、`tests/`、`docs/`。
- 本机私有输入放 `inputs/`，构建产物放 `artifacts/`，均不入 git。

## 参考项目（只读）

- `../onepluspad-2pro-macos`：工程方法、模块化驱动、`xnu-tree`、host tests、board.toml。
- `../UniXNU-sheng`：板级 manifest、porting 记录、源 pin、固件 manifest。
- `../hackios-raphael`：raphael iOS 16.5 硬件/驱动实现参考。
- `../hackios-xnu-kernel`、`../ios-raphael`：单变量实验方法、硬件事实与证据写法。
