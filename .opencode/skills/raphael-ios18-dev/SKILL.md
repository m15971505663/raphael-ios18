---
name: raphael-ios18 开发规范
description: raphael-ios18 从零重开发项目的开发入口与工程规范：门禁命令、私有输入、分支/提交、证据与设备安全边界。在 raphael-ios18 仓内开发时使用。
---

# raphael-ios18 开发规范

## 何时使用

- 在 `raphael-ios18` 仓内进行架构、工具链、内核、驱动、引导、rootfs、runtime 或设备工具开发时。

## 开工阅读（最小上下文）

1. 所有会话必读：`AGENTS.md`；本 skill 按需加载。
2. 执行会话加读：**仅自己的那张任务卡文件**（`docs/tasks/<Area>/<ID>.md`）以及该任务卡内指定的源码、`module.json`、`manifest.toml`、README。不要求通读架构、历史状态或任务队列全文。
3. 按需选读：`docs/STATUS.md`（一屏摘要）、`docs/ARCHITECTURE.md` 对应章节、`docs/SUBSYSTEMS.md` 状态生成块与 `docs/subsystems/<name>.md` 对应子系统页、`boards/raphael/board.toml` 相关小节、相关 `docs/adr/` 与 `pins/*.toml`、对应子系统 manifest。历史状态追溯才查 `docs/archive/status-2026-12.md`。
4. 本机状态与环境说明：`docs/HOST-SETUP.md`；设备/救砖操作加载工作区对应的调试、救砖 skill。

## 门禁与分支

- `main` + 短生命周期特性分支；多会话主机任务可在独立 git worktree（`tools/worktree add`，默认仓库外 `../worktrees/<name>`）并行开发，同一任务声明路径不重叠；提交前 `./tools/check` 必须通过，`main` 合并与验收只由主控执行。
- 执行会话不直接改生成的 `docs/TASKS.md` 或他人任务卡；合并后由主控更新源任务卡状态并运行 `tools/tasks generate`，以及（合并 T-FW-04 后）由主控运行 `tools/evidence --write-subsystems-md` 刷新子系统生成块。
- 主机环境：`./tools/preflight`；私有输入：`./tools/inputs`（不要打印或提交输入内容与 lock 值）。
- 改动按层验证：L0 `tools/check` → L1 主机测试 → L2 `xnu-tree verify` → L3 macOS CI 内核/驱动链接 → L4 镜像/覆盖层构建 → L5 RAM 启动冒烟+证据 → L6 持久写入（须用户明确确认、有回退）。低层未过不得宣称高层通过；L5 未过不得宣称里程碑 Gate 通过；未确认不得写闪存。主机侧纯逻辑、工具链与独立模块可在独立 worktree 并行预研，合入共享内核默认路径须符合已验证基线约束。
- 没有实现的命令不要假称存在；未验收项与状态变更写入任务卡/返回报告和证据记录，由主控汇总到任务卡状态、`docs/STATUS.md` 与子系统 manifest。

## 硬规则

- 不从旧开发仓/旧迁移仓复制代码、补丁、脚本、rootfs 覆盖、镜像或产物；旧资料只可作待复核线索。
- 硬件数字必须有出处（固定 Linux 参考源码行号、Apple 文档/模板、规格书或可重复的真机证据），默认写进 `boards/raphael/board.toml`。
- 一条路径、无多余开关：不新增无参照的 boot-arg/诊断键/fallback 状态机；`daily` 只含已验收集合。
- 新逻辑先写“能失败的测试”；协议/状态机放 `drivers/protocol/` 或模块可移植层，在主机秒级测试；胶水层只做 MMIO/IOKit/ABI 翻译。
- 测试/校验不可放宽；不要在共享代码特例化单个设备；不留死代码和注释掉的旧代码。
- 不提交 Apple IPSW/rootfs/ADT、私有头、固件/NV、真实 MAC/序列号、密钥/口令或会话日志；私有输入仅放 gitignored 的 `inputs/` 与本机 `boards/raphael/{firmware,device}.lock.toml`，`tools/check` 会拒绝其入库。
- 敏感/大产物不入库；证据归档到工作区 `调试记录/<YYYY-MM-DD>-<topic>/`（命令脱敏、日志精简、截图/摄像头互证）。

## 设备与刷机红线

- 默认只做只读采集与 RAM 启动（`fastboot boot`）；任何写手机闪存（flash/erase/format/改 GPT）前必须有可用回退镜像/备份引用、发布 manifest，并获得用户明确确认。
- 禁止 `fastboot oem lock`、`fastboot fetch`；`fastboot getvar all` 重定向到文件，不接管道；命令挂死先杀 `fastboot` 进程，再让用户长按电源+音量下 10–15 s 重进 fastboot。
- 不修改 `../备份/`、旧仓、参考项目目录；不运行含硬编码口令/路径的脚本。
- 观测优先：USB CDC-ECM 内核日志 + SSH；软件截图可能读旧扫描缓冲时以摄像头抓帧为准；设备实验一次只变一个变量并先写判决/停止条件。

## 常用命令

```sh
./tools/check          # 仓库门禁 + 主机测试（提交前必跑）
./tools/inputs         # 校验 gitignored 私有输入与本机 lock
./tools/preflight      # 主机工具链/QEMU/KVM/Docker/磁盘检查

# 目标统一入口（落地后使用；当前未实现即标注待实现）
tools/build preflight
tools/xnu-tree sync <dir> | verify <dir> | export <dir>
tools/device state | preflight | ram-boot --image ... | smoke --profile daily
```
