# M0 工程底座 — 总看板与 Gate 追踪

> 本文件保存原 `docs/TASKS.md` 的 M0 总看板与 Gate 勾选清单原文；单卡状态与验收详情以本目录下 `T-M0-*.md` 任务卡为准，活动索引由根目录 `docs/TASKS.md`（`tools/tasks generate` 生成）提供。

## 2. M0 总看板

| ID | 任务 | 状态 | 依赖 | 主要交付 |
| --- | --- | --- | --- | --- |
| T-M0-01 | 文档口径同步 + `VERSION` | done | — | 修正与 ADR 冲突的文档、补 `VERSION`、接入任务看板（已验收 `a3bebb4`） |
| T-M0-02 | `pins/*.toml` 源锁定 | done | T-M0-01 | 固定 XNU/工具链/Linux 参考/引导基线/Wi-Fi/GPU 来源（已验收 `c3be5b4`） |
| T-M0-03 | `board.toml` 核心 schema 与校验 | done | T-M0-02 | `boards/raphael/board.toml` 核心字段 + `tools/check` schema 校验（已验收 `f85929a`） |
| T-M0-04 | `board.toml` 外设字段与来源 | done | T-M0-03 | display/touch/power/keys/usb/wifi/bt 最小字段与出处（已验收 `5f93f77`） |
| T-M0-05 | `tools/xnu-tree` 原型 | done | T-M0-02 | `sync`/`verify`/`export` + 主机测试（已验收 `ba12ecf`） |
| T-M0-06 | `tools/fetch-inputs` | done | T-M0-02 | 按 pins 下载/校验上游输入工具 + 测试（已验收 `ca37de0`） |
| T-M0-07 | `tools/build` preflight + runtime 骨架 | done | T-M0-02 | `tools/build preflight`、runtime 最小构建 + 测试（已验收 `fa918c7`） |
| T-M0-08 | macOS CI vanilla XNU + hello 模块链接 | done | T-M0-02, T-M0-05 | `kernel.yml`、hello 模块、`kernel-manifest.json`、CI 成功（已验收 `27d8dc5`） |
| T-M0-09 | `boot/pack` 最小 Android boot v2 打包器 | done | T-M0-04 | pack/validate + 主机测试（已验收 `a916db7`） |
| T-M0-10 | `boot/adt` 最小 ADT 生成器 | done | T-M0-03, T-M0-04 | `board.toml + 模板 → ADT` + 校验/测试（已验收 `5eb854a`） |

### M0 Gate 追踪（ARCHITECTURE 第 10 节）

- [x] 新仓干净目录/AGENTS/架构文档/许可证/初始远端提交
- [x] `tools/check` 基线门禁 + 主机测试 + `host.yml` 通过
- [x] 私有输入准备与 `tools/inputs` 校验通过
- [x] 主机 preflight 与 macOS runner 探测记录（`docs/HOST-SETUP.md`）
- [x] `VERSION` 与文档口径同步（T-M0-01，验收 commit `a3bebb4`）
- [x] `pins/*.toml` 源锁定（T-M0-02，验收 commit `c3be5b4`）
- [x] `boards/raphael/board.toml` 最小 schema 与来源引用（T-M0-03 验收 `f85929a`、T-M0-04 验收 `5f93f77`）
- [x] `tools/xnu-tree` / `tools/fetch-inputs` 主机测试通过（T-M0-05 验收 `ba12ecf`、T-M0-06 验收 `ca37de0`）
- [x] `tools/build` preflight/runtime 骨架（T-M0-07，验收 commit `fa918c7`）
- [x] macOS CI 从 pin 构建 `kernel.macho`（含 hello 外部模块）与 `kernel-manifest.json`（T-M0-08，验收 commit `27d8dc5`，CI run `52243104410`）
- [x] `boot/pack`、`boot/adt` 生成/校验/测试（T-M0-09 验收 `a916db7`、T-M0-10 验收 `5eb854a`）
- [x] M0 总门禁：`./tools/check` 全绿（99 tests）、纯工具主机测试通过、不依赖旧仓代码；macOS `kernel.yml` 从 pin 构建 `kernel.macho` + hello 模块成功（run `52243104410`）
