# 任务看板（TASKS）

> 更新时间：2026-12-30
> 当前阶段：**M0 已验收关闭；M1 主机侧与真机胶水线已验收（T-M1-23～26 已验收）；T-M1-16 待设备上线且用户确认后执行 RAM 启动冒烟。M2 主机侧串行任务已全部验收（T-M2-01～15、T-M2-17～19）；仅剩设备侧 T-M2-16 待手机恢复 + T-M1-16；Userland 方案 B（macOS CI runner Xcode SDK）已打通（T-M2-19），T-M2-02/11/12 均已完成；M1/M2 Gate 尚未宣称通过。**
> 架构依据：[`ARCHITECTURE.md`](ARCHITECTURE.md) 第 10 节；高层状态：[`STATUS.md`](STATUS.md)

本文件是主控会话与执行会话之间的任务队列。高层进展仍写入 `docs/STATUS.md` / `docs/SUBSYSTEMS.md`，本文件只维护任务拆分、依赖、验收和派发状态。

---

## 1. 工作流与规则

1. 用户在**主控会话**索取任务；主控给出任务 ID + 执行提示（见下方模板）。
2. 用户**新开执行会话**粘贴提示；执行会话只做该任务，不跨任务扩展范围。
3. 执行会话结束前：运行验收命令、提交并推送（遵循 `AGENTS.md`）、更新相关文档/证据，并返回固定报告。
4. 用户回到主控会话报告“任务 ID + 结果 + commit/证据路径”；主控检查 `git log`/`git diff`、验收命令和证据，通过后才更新本看板状态。
5. **worktree 并行开发 + 设备锁串行**：多个执行会话可在各自独立 git worktree（经 `./tools/worktree add <name>` 创建，默认在仓库外 `../worktrees/<name>`，分支 `feat/<name>`）并行开发不同任务；同一任务/模块声明路径不得被两个执行会话同时修改；`main` 合并、验收与本文件状态更新只由主控执行。触机操作必须经 `./tools/device`（内置跨 worktree 排他文件锁 `/tmp/raphael-device.lock`）串行执行，禁止在并行会话期间绕过锁直接裸跑 `fastboot` 触机命令；设备操作不可并行。
6. 状态值：`todo`（待派发）· `doing`（已派发，执行中）· `review`（执行完成，待主控验收）· `done`（已验收）· `blocked`（有明确阻塞）。
7. **`docs/TASKS.md` 状态由主控更新**；执行会话不要修改任务状态，只更新任务要求改动的 `STATUS.md`/`SUBSYSTEMS.md`/代码/测试/证据。
8. 每个任务必须满足：`./tools/check` 通过、新增测试能抓到缺陷、无私有/敏感内容入库、证据可追溯；否则退回执行会话或记为 `blocked`。
9. 一个任务若发现范围过大，执行会话应立即停下报告，由主控拆成子任务，不硬塞进同一会话。

### 执行会话开场模板

```text
工作目录：/home/zengfan/文档/默认项目/k20pro/raphael-ios18
先读 AGENTS.md、docs/ARCHITECTURE.md、docs/STATUS.md、docs/SUBSYSTEMS.md、docs/TASKS.md，并加载 skill raphael-ios18-dev。

执行任务：<T-Mx-xx 标题>
只做 docs/TASKS.md 中该任务卡的范围；不修改 docs/TASKS.md 状态。
完成后提交并 push，返回固定报告。
```

### 并行执行会话补充规则（T-FW-02 起生效）

- 并行执行会话在 `tools/worktree add` 创建的独立 worktree 中工作（开场模板的工作目录改为该 worktree 绝对路径），分支为 `feat/<任务ID>`。
- 执行会话**不修改 `docs/TASKS.md` 状态、不直接改 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`**（有单独负责这些文件的任务卡除外）；只改任务卡声明的代码/测试与 `调试记录/<date>-<topic>/` 证据，完成后 push 分支并返回固定报告，主控逐个合并并跑全量 `./tools/check`。
- 所有手机操作一律调用 `./tools/device` 子命令利用其设备锁互斥；需要排队时显式传 `--wait-lock <秒>`，不手写并行轮询 fastboot 的临时脚本。

### 执行会话返回报告模板

```text
任务：T-Mx-xx
结果：完成 / 阻塞 / 失败
提交：<commit sha>
验证：<执行的命令与结果，例如 ./tools/check 全绿>
证据/产物：<文件路径、CI run、日志/截图路径>
未测/遗留：<...>
```

---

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

---

## 3. M0 任务卡

### T-M0-01 — 文档口径同步 + `VERSION`

- **状态**：done（验收 commit `a3bebb4`）
- **依赖**：无（首个可派发任务）
- **目标**：消除 ADR-0003/0004/0005 已定决策与旧文档的冲突；把 `docs/TASKS.md` 接入开工入口；补项目版本文件。
- **范围**：
  - `docs/STATUS.md`：M0 待办中 `pins/*.toml` 的描述改为“自研引导链参考规范/测试基线、XNU、Linux 参考、工具链、Wi-Fi/GPU 参考来源、Apple 输入声明”，不再把 Aloha/UniXNU/DarwinBoot 作为上游 pin；`host.yml` 已在已完成项，待办中不要重复列为未完成；顶部增加任务看板入口。
  - `docs/SUBSYSTEMS.md`：`wifi` 行改为 `mainline mac80211/cfg80211 + wpa_supplicant`（ADR-0005）；`gpu` 行改为自研 TurnipMetal 式（driver/backend/compiler，ADR-0004）；加任务看板入口。
  - `AGENTS.md`：第 1 节“开工必读”加入 `docs/TASKS.md`；第 2 节 `pins/` 描述与 ADR-0003 对齐；第 3 节删除或明确标注不存在的 `make validate/test/runtime`，只保留真实入口 `./tools/check`、`./tools/inputs`、`./tools/preflight` 与“目标入口（待实现）”。
  - `docs/ARCHITECTURE.md`：目标 `pins/` 目录列出 `wifi.toml`；检查并修正残留的“复用上游 UEFI/UniXNU/DarwinBoot”类表述；将附录 A.1 的 ADT 模板路径示例与实际私有输入路径约定对齐（只写约定，不写私有内容）。
  - `README.md`：先读列表加入 `docs/TASKS.md`，当前状态补充任务看板说明。
  - 新增 `VERSION`，内容 `0.1.0`（换行结尾）。
  - 不修改工具/代码行为；不修改 ADR 已定决策。
- **非目标**：写 `pins/*.toml`、`board.toml` 或任何实现代码。
- **依赖/参考**：`docs/adr/0003-boot-chain-self-developed.md`、`0004-gpu-turnipmetal-style.md`、`0005-wifi-mac80211-wpa-supplicant.md`、`docs/HOST-SETUP.md`。
- **验收**：
  - [x] `./tools/check` 全绿。
  - [x] `docs/STATUS.md` 待办不再要求 pin 上游 UEFI/UniXNU/DarwinBoot；`docs/SUBSYSTEMS.md` Wi-Fi/GPU 行与 ADR 一致。
  - [x] `AGENTS.md`、`README.md`、`STATUS.md` 都指向 `docs/TASKS.md`；`VERSION` 存在且内容正确。
  - [x] 更新 `docs/STATUS.md` 变更记录/待办状态；不改 `docs/TASKS.md` 状态。
- **证据**：commit `a3bebb4`、`./tools/check` 输出（静态检查通过 + 14 项主机测试）、CI run `52221118563` 成功。

### T-M0-02 — `pins/*.toml` 源锁定

- **状态**：done（验收 commit `c3be5b4`）
- **依赖**：T-M0-01
- **目标**：把 M0 构建/取证需要的外部来源与工具固定为可复现 pin；所有 URL/commit/版本必须真实核验，不猜不抄旧仓。
- **范围**：
  - 新建：
    - `pins/xnu.toml`：`apple-oss-distributions/xnu` 的 `xnu-11215.81.4` URL + 精确 commit；`darwin-xnu-build` 来源/commit（先查证参考项目与上游实际来源，无法确认则报告阻塞，不编造）；macOS runner/配置信息（`macos-15-intel`、Xcode 记录）。
    - `pins/boot.toml`：自研引导链参考规范/测试基线（ADR-0003；**不 pin** 上游 Aloha/UniXNU/DarwinBoot 代码）；Apple D22AP 输入的逻辑声明/校验约定（不写入私有文件内容）。
    - `pins/linux-reference.toml`：用于 `board.toml` 行号来源的 Linux 内核/DTS 仓库 URL + 精确 commit（覆盖 raphael/sm8150/qcom 相关文件）。
    - `pins/wifi.toml`：mainline Linux `cfg80211/mac80211` 来源 commit + `wpa_supplicant` 上游 URL/版本/commit（ADR-0005）。
    - `pins/gpu-userland.toml`：自研 TurnipMetal 式栈所需第三方参考/构建工具 pin（如 Mesa/LLVM 等实际引用者；ADR-0004；无预编译黑盒）。
    - `pins/tooling.toml`：`ldid` 版本/来源/哈希（本机 `v2.1.5-procursus8`）、Python 依赖版本（`remotezip`、`lzfse` 等）、构建/测试所需工具版本或镜像基线。
  - 如实际文件名与架构不同，同步更新 `docs/ARCHITECTURE.md` 目标目录树。
  - 新增主机测试（如 `tests/test_pins.py`）：验证必需 pin 文件存在、TOML 结构完整、commit 为合法哈希/版本非空、不包含私有输入/密钥路径；测试必须能抓到“缺文件/缺 commit/空版本”的缺陷。
  - 更新 `docs/STATUS.md` 中 pins 待办为已完成（只更新本任务范围）。
- **非目标**：不实现 `tools/fetch-inputs` 或构建工具；不把上游源码复制进仓库；不写入真实私有锁值。
- **验收**：
  - [x] `./tools/check` 全绿（含新增 pins 测试）。
  - [x] 每个来源的 URL/commit/tag 经 `git ls-remote`、释放页或本地已存在固定文件核验，核验结果写入返回报告。
  - [x] `pins/boot.toml` 无上游 UEFI/UniXNU/DarwinBoot 代码 commit。
  - [x] 更新 `docs/STATUS.md`；不改 `docs/TASKS.md` 状态。
- **证据**：commit `c3be5b4`、`./tools/check` 输出（23 项主机测试全绿）、CI run `52223192236` 成功、各 pin 核验摘要见任务报告。

### T-M0-03 — `board.toml` 核心 schema 与校验

- **状态**：done（验收 commit `f85929a`）
- **依赖**：T-M0-02
- **目标**：建立 `boards/raphael/board.toml` 最小 schema 及核心字段（身份/ADT/内存/存储），所有关键数字有来源引用，并由 `tools/check` 校验。
- **范围**：
  - 新建 `boards/raphael/board.toml`：`schema_version = 1`；包含 project 身份（name/device/soc）、`adt`（模板引用/身份等）、`memory`（XNU owned window 等）、`storage`（boot/userdata 根分区/HFS+ 等），字段来源遵循 `docs/ARCHITECTURE.md` 4.1/4.3 与附录 A.1；私有值（MAC/序列号/校准）不得写入。
  - 每个关键数字带 `source`（固定 Linux 参考文件路径+行号、Apple 模板/规范、或可复核证据 ID）；无法取证的字段不编造数字，在 `docs/STATUS.md` 登记待取证。
  - 扩展 `tools/check`：校验 `board.toml` 必需 section/schema_version/source 格式；扩展测试（如 `tests/test_board.py`）覆盖缺 section、缺来源、非法类型等失败用例。
  - 更新 `docs/STATUS.md` 对应进展。
- **非目标**：不填 display/touch/power/usb/wifi/bt 等外设详尽字段（T-M0-04）；不改其它子系统实现。
- **验收**：
  - [x] `./tools/check` 全绿；新测试在旧校验缺失/坏 fixture 上失败。
  - [x] `board.toml` 中每个关键数字都有可追溯 source；无私有/敏感值。
  - [x] 更新 `docs/STATUS.md`；不改 `docs/TASKS.md` 状态。
- **证据**：commit `f85929a`、`./tools/check` 输出（38 项主机测试全绿）、CI run `52224347593` 成功、证据 `调试记录/2026-12-28-board-toml/`、`tools/inputs` 65 entries 通过。

### T-M0-04 — `board.toml` 外设字段与来源

- **状态**：done（验收 commit `5f93f77`）
- **依赖**：T-M0-03
- **目标**：补齐 M0 要求的板级外设最小事实与来源引用（display/touch/platform power/keys/usb/wifi/bt），维持单一事实来源。
- **范围**：
  - 在 `boards/raphael/board.toml` 增加/完善：
    - `display`：分辨率、面板类型、M0 所需最小上电/DCS 参数来源；
    - `touch`：GT9886 芯片/总线/地址/配置来源；
    - `platform/power`：PMIC/PON/RTC/充电输入等最小事实与来源；
    - `keys`、`usb`（DWC3/CDC-ECM）、`wifi`/`bluetooth`（WCN3990 传输、固件组、供电/时钟来源）。
  - 详细时序/寄存器/校准不在本任务硬填：只落有来源的最小字段；未取证项登记 `docs/STATUS.md` / 子系统后续任务，不写魔法数字。
  - 按需扩展 `tools/check` schema 校验与测试（覆盖新增 section/source）。
  - 更新 `docs/STATUS.md`（及 `docs/SUBSYSTEMS.md` 如状态变化）。
- **非目标**：不写驱动代码、ADT 生成器或完整面板命令序列。
- **验收**：
  - [x] `./tools/check` 全绿；新增/修改字段均有来源引用。
  - [x] 私有值（真实 MAC/序列号/校准）未入库。
  - [x] 更新 `docs/STATUS.md`；不改 `docs/TASKS.md` 状态。
- **证据**：commit `5f93f77`、`./tools/check` 输出（44 项主机测试全绿）、CI run `52226003213` 成功、证据 `调试记录/2026-12-28-board-peripherals/`、`tools/inputs` 65 entries 通过。

### T-M0-05 — `tools/xnu-tree` sync/verify/export 原型

- **状态**：done（验收 commit `ba12ecf`）
- **依赖**：T-M0-02
- **目标**：实现 Git 提交式 XNU 补丁工作流工具原型，替代扁平补丁/`stage-*.sh`。
- **范围**：
  - 新建可执行 `tools/xnu-tree`（Python，遵循仓库工具风格/无硬编码私有路径）：`sync <dir>`（按 `pins/xnu.toml` 检出固定 XNU + darwin-xnu-build 基线，初始化 Git 基线提交）、`export <dir>`（把本地提交导出到 `kernel/patches/<version>/<area>/NNNN-*.patch` + `.license` + `series`，应用失败即中止，无 fuzz/skip）、`verify <dir>`（从 pin 重建并校验导出可复现/树哈希）。
  - 建立 `kernel/patches/...` 目标目录结构（如无实际补丁可保留空骨架，但导出/应用逻辑必须可测试）。
  - 新增主机测试 `tests/test_xnu_tree.py`：用本地临时 Git 仓库/fixture 覆盖成功 roundtrip、补丁应用失败中止、导出确定性、`verify` 发现差异失败等；测试不依赖网络/大源码。
  - 更新 `docs/STATUS.md` 待办。
- **非目标**：不在本任务实际构建 XNU 内核（T-M0-08）；不导入旧仓补丁。
- **验收**：
  - [x] `./tools/check` 全绿；测试在故意破坏导出/补丁时失败。
  - [x] 工具帮助/错误信息清晰，失败返回非零；无 fuzz/skip/强制选项。
  - [x] 更新 `docs/STATUS.md`；不改 `docs/TASKS.md` 状态。
- **证据**：commit `ba12ecf`、`./tools/check` 输出（56 项主机测试全绿）、CI run `52227945535` 成功。

### T-M0-06 — `tools/fetch-inputs`

- **状态**：done（验收 commit `ca37de0`）
- **依赖**：T-M0-02
- **目标**：按 `pins/*.toml` 下载/校验上游源码与受限输入，做到缺失/不一致一次列全，供构建 preflight 使用。
- **范围**：
  - 新建可执行 `tools/fetch-inputs`：读取 `pins/*.toml`（兼容 T-M0-02 实际 schema）；支持校验本地缓存/写入到 gitignored 目录（如 `research/` 或 `artifacts/` 下缓存）；输出每个 pin 的 present/missing/mismatch；不打印/不提交私有输入内容或密钥。
  - 新增主机测试（如 `tests/test_fetch_inputs.py`）：用本地临时 Git 仓库/模拟失效哈希验证成功/缺失/损坏/无网络 fixture；测试不访问外网。
  - 更新 `docs/STATUS.md`。
- **非目标**：不把 Apple 私有输入搬进仓库；不实现完整 rootfs 构建。
- **验收**：
  - [x] `./tools/check` 全绿；测试覆盖缺失/不匹配失败。
  - [x] 对缺失 pin 一次列出全部问题且返回非零；无硬编码口令/私有路径。
  - [x] 更新 `docs/STATUS.md`；不改 `docs/TASKS.md` 状态。
- **证据**：commit `ca37de0`、`./tools/check` 输出（64 项主机测试全绿）、CI run `52234267370` 成功。

### T-M0-07 — `tools/build` preflight + runtime 最小骨架

- **状态**：done（验收 commit `fa918c7`）
- **依赖**：T-M0-02
- **目标**：提供统一构建入口的最小骨架和可复现 runtime 构建基础，供后续 T-M0-08/M1 扩展。
- **范围**：
  - 新建可执行 `tools/build`：`preflight` 汇总检查主机环境（复用/调用 `tools/preflight`）、私有输入（`tools/inputs`）、pins 完整性及磁盘/输出路径，一次列出全部问题并返回非零；不产生半成品构建。
  - 建立 `runtime/overlay.toml` 最小合法 schema（可先空条目/最小约定）与 `runtime/build.py`（或等价模块）最小 `build`：解析 overlay、确定性输出 `manifest.json` + tar/目录（固定 mtime/owner/order 字节稳定），不实现设备 install/verify/rollback（后续任务）。
  - `tools/build runtime` 接入该最小构建并支持输出目录参数；`host.yml` 保持 `./tools/check`，如新增 CI 步骤必须可在无特权 Ubuntu runner 运行。
  - 新增主机测试（`tests/test_build.py` 等）：preflight 失败场景、runtime 双次构建字节一致、非法 overlay 报错；不依赖本机 KVM/私有输入。
  - 更新 `docs/STATUS.md`。
- **非目标**：不构建内核/rootfs；不实现设备覆盖层安装/回滚；不修改 `host.yml` 为需要本机特权/LFS 的流程。
- **验收**：
  - [x] `./tools/check` 全绿；runtime 双次构建哈希一致；preflight 缺失项可失败。
  - [x] `docs/STATUS.md` 更新；不改 `docs/TASKS.md` 状态。
- **证据**：commit `fa918c7`、`./tools/check` 输出（71 项主机测试全绿）、CI run `52234820357` 成功（含 runtime skeleton 构建步骤）、`./tools/build preflight` 通过（13 pins config、13 cache 未拉取警告）。

### T-M0-08 — macOS CI：vanilla XNU + hello 外部模块链接 spike

- **状态**：done（验收 commit `27d8dc5`）
- **依赖**：T-M0-02, T-M0-05
- **目标**：验证 M0 最大技术风险：固定 pin 下在 macOS CI 构建 vanilla XNU，并通过最小树内链接 hook 链接一个外部驱动模块，产出 `kernel-manifest.json`。
- **范围**：
  - 新建 `.github/workflows/kernel.yml`（`macos-15-intel`，记录 runner image/Xcode；按 `pins/xnu.toml`）：同步/应用基线（基于 `tools/xnu-tree` 或明确脚本）、构建 vanilla XNU、构建并链接最小 hello 外部模块（如 `drivers/common/hello/` 含 `module.json`、源码、README/tests）、生成 `kernel-manifest.json`（commit、xnu pin、patch 树哈希、模块清单/哈希、kernel SHA256）并上传 artifact。
  - 若需要树内补丁，新增最小通用适配/链接 hook patch 到 `kernel/patches/<version>/...` 并带 `.license`/series；禁止 `stage-*.sh`/fuzz/旧仓补丁。
  - 若 spike 证明外部模块链接不可行：停止硬凑，记录失败证据与备选方案 ADR 草案（遵守 ADR-0002 的重新决策条件）。
  - 新增主机测试/校验（`module.json` schema、manifest 字段校验等，按适用）；更新 `docs/STATUS.md` 与 `docs/SUBSYSTEMS.md` 的 core-kernel 状态/证据引用（不写冗长日志）。
- **非目标**：不启动真机、不实现业务驱动；不引入旧仓补丁/脚本。
- **验收**：
  - [x] GitHub Actions `kernel.yml` 在 `macos-15-intel` 成功，artifact 包含 `kernel.macho`/等价内核与 `kernel-manifest.json`。
  - [x] 链接产物中可验证 hello 模块存在（日志/manifest/符号检查），本地 `./tools/check` 全绿。
  - [x] 返回报告给出 run ID、artifact 名、kernel sha256、验证方式；更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`。
- **证据**：commit `27d8dc5`、CI run `52243104410` 成功；artifact `kernel-macho`：`kernel.macho` sha256 `07f3d8b7260a964fcf291d41eb1b47ee24e296d67e50091b6ff39718eb628b8c`（13,499,904 B，含 `raphael-ios18-hello-module` marker 1 次）、`kernel-manifest.json` 校验通过；本地 `./tools/check` 79 项通过；`xnu-tree verify` 通过。

### T-M0-09 — `boot/pack` 最小 Android boot v2 打包器

- **状态**：done（验收 commit `a916db7`）
- **依赖**：T-M0-04
- **目标**：实现可复现的 Android boot v2 镜像打包/校验工具，为 M1 `fastboot boot` 做准备。
- **范围**：
  - 新建 `boot/pack/`（Python 模块/CLI）：解析/生成 Android boot image v2 头与段（kernel、ramdisk/ADT payload、bootargs、页面大小/对齐/版本/校验），输入参数来自 CLI 与 `board.toml` 必要约束；输出确定性镜像；提供 inspect/validate 拒绝非法头/越界/尺寸不符。
  - 参考 Android boot image v2 公开格式、`board.toml` 与项目参考文档（只读；不复制旧仓脚本）。
  - 新增主机测试（`tests/test_boot_pack.py` 或 `boot/pack/tests`）：合成 payload 打包/解析往返、头字段/对齐/哈希、错误输入失败。
  - 更新 `docs/STATUS.md`。
- **非目标**：不实际生成可启动真机镜像（M1）；不改 ABL/GPT。
- **验收**：
  - [x] `./tools/check` 全绿；测试覆盖头部/对齐/损坏输入。
  - [x] 输出确定性可复现；无私有输入依赖。
  - [x] 更新 `docs/STATUS.md`；不改 `docs/TASKS.md` 状态。
- **证据**：commit `a916db7`、`./tools/check` 输出（89 项主机测试全绿）、CI run `52247198074` 成功。

### T-M0-10 — `boot/adt` 最小 ADT 生成器

- **状态**：done（验收 commit `5eb854a`）
- **依赖**：T-M0-03, T-M0-04
- **目标**：实现 `board.toml + Apple D22AP 模板 → ADT` 的最小生成/校验工具，模板只从本机私有输入读取，不入库。
- **范围**：
  - 新建 `boot/adt/`（Python 模块/CLI）：读取 `boards/raphael/board.toml` 与本地模板路径（默认读取 gitignored 私有输入，如 `inputs/apple/.../base-d22ap.adt`，允许 CLI 覆盖路径），生成/校验 ADT 字段与结构、输出 sha256/manifest；不得把 Apple 模板内容/D22AP 原始文件提交仓库。
  - 新增主机测试（`tests/test_boot_adt.py`）：用合成最小 ADT/结构 fixture 测试字段生成、校验、缺字段/坏结构失败；可选本地 smoke 验证使用本机私有模板，但测试不得依赖私有文件存在或网络。
  - 更新 `docs/STATUS.md`（记录本机验证结果但不写私有数据/完整内容）。
- **非目标**：不生成最终启动镜像（T-M0-09/M1）；不改变 ADT 基线策略（改 baseline 需证据 + 单独任务）。
- **验收**：
  - [x] `./tools/check` 全绿；单元测试不依赖私有输入；本地有 `inputs/` 时可生成并校验 ADT（报告路径与 sha256）。
  - [x] 无 Apple 私有文件/内容入库。
  - [x] 更新 `docs/STATUS.md`；不改 `docs/TASKS.md` 状态。
- **证据**：commit `5eb854a`、`./tools/check` 输出（99 项主机测试全绿）、CI run `52248042101` 成功、本机私有模板 smoke 生成/校验 186,084 B / sha256 `9e670987…`（输出不入库，记录 `调试记录/2026-12-28-adt-smoke/`）。

---

## 4. M1 总看板

> 阶段目标：**M1 引导与内核地基**（见 `docs/ARCHITECTURE.md` 第 10 节）：自研引导链最小链路、ADT、boot v2 打包、CPU 8 核/PSCI、platform 最小时钟/PMIC/PON/RTC、UFS + HFS+ 只读挂载、USB CDC-ECM + 内核日志/SSH、recovery profile。

| ID | 任务 | 状态 | 依赖 | 主要交付 |
| --- | --- | --- | --- | --- |
| T-M1-01 | profiles/bootargs/子系统清单与校验规则 | done | M0 Gate | `boards/profiles/*.toml`、`boards/raphael/modules.toml`、M1 子系统 manifest、`tools/check` 规则与测试（已验收 `0c49448`） |
| T-M1-02 | 驱动模块框架与主机测试/CI 扩展 | done | T-M1-01 | `module.json` 校验、`tools/build drivers`、通用化 `kernel.yml`/`kernel-manifest.json`（已验收 `9da98ec`） |
| T-M1-03 | `power-policy` 可移植策略模块 | done | T-M1-02 | `drivers/protocol/power-policy`（restart/PON/halt 纯逻辑）+ host tests（已验收 `3e4849b`） |
| T-M1-04 | `tools/device` 只读骨架 | done | M0 Gate | `state`/`preflight`/`logs`/`ssh`（只读）+ mock tests（已验收 `43951a3`） |
| T-M1-05 | Boot 交接契约与 `boot/menu` 选择器 | done | T-M1-01 | 自研 stage0/UEFI/menu/darwin 共享契约头 + profile 选择逻辑 + host tests（已验收 `71cd8ef`） |
| T-M1-06 | `boot/stage0` 最小入口 | done | T-M1-05 | ABL 入口/一次性启动请求/交接 UEFI 的最小 freestanding 实现 + host tests（已验收 `8a9b3a5`） |
| T-M1-07 | `boot/uefi` 最小环境 | done | T-M1-05 | 内存图/设备路径/块设备/FAT 只读/基础运行时最小实现 + host tests（已验收 `aefddae`） |
| T-M1-08 | `boot/darwin` 最小交接 | done | T-M1-05 | bootargs 组装、内存交接、ADT 传递、XNU 入口交接 + host tests（已验收 `410e91b`） |
| T-M1-09 | `tools/build boot` 与引导链集成打包 | done | T-M1-06/07/08 | 自研引导链组件 + kernel + ADT + profile bootargs → 确定性 boot v2 镜像/manifest（已验收 `7d28f36`） |
| T-M1-10 | `platform`：SPMI/PMIC/PON/RTC 最小驱动 | done | T-M1-02, T-M1-03 | SPMI/PMIC/PON/RTC 最小驱动、platform 语义接口、host tests、CI 链接（已验收 `32d5319`） |
| T-M1-11 | `platform`：最小时钟/RPMh | done | T-M1-10 | UFS/USB/CPU bring-up 所需最小时钟/RPMh vote 模块 + host tests（已验收 `57317fe`） |
| T-M1-12 | `cpu`：PSCI 8 核 bring-up | done | T-M1-10, T-M1-11 | 8 核 PSCI 启动/拓扑最小实现 + host tests（已验收 `61e2f94`） |
| T-M1-13 | `storage`：UFS + HFS+ 只读根卷 | done | T-M1-10, T-M1-11 | UFS 最小驱动、HFS+ 只读根卷挂载（复用 XNU HFS+）（已验收 `eef349a`） |
| T-M1-14 | `usb`：DWC3 device + CDC-ECM + UDP 日志 | done | T-M1-10, T-M1-11 | DWC3 device、CDC-ECM、内核日志 UDP 5140 传输（已验收 `a01be3f`） |
| T-M1-15 | M1 最小 recovery 诊断载荷（init/网络/SSH） | blocked | T-M1-13, T-M1-14 | 用户决策 2026-12-28：SSH/recovery 用户态载荷延后至 M2，不阻塞 M1 Gate |
| T-M1-16 | M1 RAM 启动冒烟与 Gate 证据（无 SSH） | doing | T-M1-04, T-M1-09～14, T-M1-23～35, T-M1-PRE-01 | 2026-12-30/31 用户授权有界 RAM-only 闭环；T-M1-35 已验收（run `52875929901` 裸机 kernel）；ADT CPU facts（timebase 19200000、8 CPU、MPIDR）修复 `2ba34b7`；retry-9 到达玫瑰 `XNU_START_ENTRY` 后停住（无蓝/bringup/日志），根因定位为开源 start.s 32 MiB L2 block 偏移不一致并修复 `1d515c6`（kernel padding 0xF84000、kernel_base 0x81004000、virt_base 0xfffffe0006000000）；retry-10 镜像 `24e33504…` 已构建校验，等用户重进 fastboot（当前玫瑰 halt/offline）后单次 RAM boot |
| T-M1-27 | 引导链 XNU 镜像布局修复（Mach-O 段加载/flatten + boot_args/ADT 可映射重排） | done | T-M1-16 阻塞取证（`3484110`） | Mach-O 段 flatten（BSS/入口/哈希/manifest 校验）+ boot_args/ADT 可映射重排 + host tests/mutation + 真实 kernel artifact 构建/映射验证（已验收 `50d3c17`） |
| T-M1-28 | ABL boot handoff 兼容修复（appended FDT 单变量 + 证据化镜像布局） | done | T-M1-16 retry-1（`51b5fed`） | stock 只读解析确认 appended FDT；device target 显式 `--fdt` + gzip 后追加/校验/manifest；真实 kernel 重建镜像 5,517,312 B sha256 `68b34ab6…`，仅 kernel_size/id 变化；host tests/mutation 通过（已验收 `c5f0efb`）；ABL 真机接受度待 T-M1-16 |
| T-M1-29 | RAPHAEL-specific FDT 生成/叠加与镜像构建（FDT 兼容性单变量） | done | T-M1-16 retry-2（`8b35d33`）, T-M1-28（`c5f0efb`） | stock base + dtbo #15 overlay 生成 RAPHAEL FDT（717,892 B sha256 `12e9f21d…`，board-id 0x28/msm-id 0x153/2042 节点等）并纳入 device manifest/校验；镜像 5,738,496 B sha256 `5d35857e…`，双构建一致（已验收 `b77ecb5`）；retry-3 证明 ABL 接受并离开 fastboot |
| T-M1-30 | Post-handoff 早期可观测性：root mount 前 USB 内核日志通道/阶段诊断 | done | T-M1-16 retry-3（`6c81236`）、T-M1-24/26/27/29 | XNU 补丁 core/0004 改为 `bsd_init` root mount 前（`net_init_run` 后）启动 USB/log sink；ring 保留/bringup 日志早期 flush、失败不阻止 root mount；host/mutation 测试 + kernel CI 成功（已验收 `167ed8a`/`189bf07`，CI run `52752763643`）；retry-4 实测无新内核日志，失败早于该钩子 |
| T-M1-31 | 引导链/XNU 早期阶段指示：ABL splash framebuffer 进度条（屏显）+ bringup 早期阶段色标 | done | T-M1-16 retry-4（`fa54f2a`）、T-M1-27/30 | `drivers/common/early-stage` + `boot/device`/bringup 阶段色标（white/yellow/cyan/green/blue/magenta/orange/purple/teal/red失败条带）；board/pins 来源化 splash fb `0x9c000000`/`0x2400000`/RGBA8888/4320 stride；host tests/mutation + kernel CI 成功（已验收 `387d45c`/`891436f`，CI run `52764614183`）；retry-5b 实测捕获 white→cyan→black |
| T-M1-32 | Post-cyan 定位：boot chain 异常向量/更细阶段 + XNU arm_init 早期色标 | done | T-M1-16 retry-5b（`ae39b13`）、T-M1-31（`387d45c`） | boot chain VBAR_EL1/EL2 异常向量 + 持久异常红白条带/halt；stage1 绿→浅绿阶段色/失败原因底色；XNU `arm_init` 入口蓝标（core/0001 更新）；host tests/mutation + kernel CI 成功（已验收 `63a5ccf`/`67a4030`，CI run `52780457790`）；retry-6 捕获异常条带（实测 blue/white → BGRX 颜色顺序） |
| T-M1-33 | 引导链异常诊断/修复：BGRX 色序修正 + 异常故障码屏显（vector/ESR/ELR/FAR/阶段）与早期异常根因排查 | done | T-M1-16 retry-6（`38d229a`）、T-M1-32（`63a5ccf`） | 根因：MMU-off Device 内存未对齐多字节访问 alignment fault（旧链 32 条 LDUR/STUR，首条在 `raphael_stage0_prepare`）→ `-mstrict-align` + freestanding mem* + 回归扫描；BGRX 色序修正（`board.toml`/writer/表）；异常故障页 12×20 黑白格 30B record（RFLT/version/slot/stage/EL/ESR/ELR/FAR/SPSR/CRC16）+ `tools/decode-stage-fault.py`；测试/解码 roundtrip；单变量镜像 5,742,592 B `7b17ad20…`（已验收 `edf9928`）；retry-7 证明修复生效并到达 `BOOT_STAGE1_PREPARED`/XNU 跳转 |
| T-M1-34 | XNU `start.s` 最早阶段色标（BGRX 新 kernel）+ XNU 早期停滞定位 | done | T-M1-16 retry-7（`1c7aeed`）、T-M1-33（`edf9928`） | 修正：开源 start.s 在 VMAPPLE/KDK 未编译（start.o 由 KDK 提供）；新增 `osfmk/arm64/raphael_start.s` 入口 stub 设为 `_raphael_start`：MMU/cache off 写 BGRX 玫瑰 `XNU_START_ENTRY` 全屏后 `b __start`（保护 x0/寄存器/SP/EL/DAIF），保留 arm_init 蓝；新 kernel `10fd7006…`/image `bf0ca5bd…`；kernel CI `52820958881` 成功（已验收 `bf9235d`/`61f5104`）；retry-8 证实入口 stub 真机执行、卡在 KDK start.o 的 VMAPPLE PAC HVC |
| T-M1-35 | 裸机 RAPHAEL XNU 机器配置（去 KDK/VMAPPLE）与无 KDK 内核构建 | done | T-M1-16 retry-8（`9f96459`）、T-M1-34（`bf9235d`）、T-M1-33 | 裸机 `RAPHAEL` 机器配置（`nos_arm_asm`+`nos_arm_pmap`、无 VMAPPLE/PAC/APPLEVIRTUALPLATFORM、不 force-load KDK；开源 `start.s`/pmap/asm；最小 board_config/MASTER/编译缺口修复/导出过滤）+ 入口色标 + CI/manifest/tests；实现 `245a1e9`，kernel CI run `52875929901` 成功（`kernel.macho` 13,631,984 B `590949c0…`，入口 `0xfffffe00073d9488` 开源 `start.s` marker，全镜像 `hvc=0`/`mov #0xc100=0`/无 PAC，13 模块 marker 命中），`tools/xnu-tree verify` 7 patches tree `0e38f718…`/core `d5f3e4a5…`；证据回填 `95b4139`；未接触设备/未写闪存 |
| T-M1-17 | 引导链主机端到端集成与 stage0 payload 生成 | done | T-M1-05, T-M1-06, T-M1-08, T-M1-09 | `stage0` payload 生成器 + stage0→menu→darwin→XNU 入口 mock 端到端 host 测试（已验收 `2e4f63f`） |
| T-M1-18 | DarwinLoader → XNU `boot_args` 映射与入口 ABI 适配 | done | T-M1-08, T-M1-17 | 按 pinned XNU 源码定义映射 handoff/config/ADT → Apple `boot_args` 与 arm64 入口寄存器约定 + host tests（已验收 `925070e`） |
| T-M1-19 | 真机 boot/ABL 布局只读取证（boot v2/加载地址/AVB） | done | T-M1-04, T-M1-PRE-01 | 只读采集 fastboot getvar 与本地 boot 备份解析；board.toml 记录来源化 boot v2/AVB 事实；证据归档（已验收 `9f0d2d7`） |
| T-M1-20 | `boot/pack` Android boot v0/v2 支持与 `board [boot]` 事实消费 | done | T-M1-09, T-M1-19 | v0 header pack/parse/validate + v0/v2 地址/页大小/校验公式 + CLI 自动识别 + 测试（已验收 `ebe83c4`） |
| T-M1-21 | `tools/device` 受控 `ram-boot`（RAM 启动，不写闪存） | done | T-M1-04, T-M1-20 | `fastboot boot` 安全封装（校验镜像/设备/超时/恢复提示/合并输出/绝不写 flash）+ mock tests（已验收 `c5c06b4`） |
| T-M1-22 | M1 启动初始化序列 host 集成测试（platform/clock/CPU/UFS/USB 后端串接） | done | T-M1-10～T-M1-14 | 跨模块 mock 后端初始化顺序/失败传播/只读挂载/USB 日志帧 host harness + tests（已验收 `57cfdae`） |
| T-M1-23 | 真机引导镜像布局与 ABL→引导链入口集成 | done | T-M1-09, T-M1-17～20 | 有来源的 ABL 可加载镜像/真实内存布局/入口契约、引导链组件加载与确定性真机镜像 + host tests（已验收 `dae4ac0`） |
| T-M1-24 | XNU 内核启动适配与 `platform`/`clock`/`cpu` 真机后端胶水 | done | T-M1-10～12, T-M1-18, T-M1-23 | 最小 XNU 启动/链接 hook、`boot_args` 消费、SPMI/GCC/RPMh/PSCI 真机后端胶水 + CI 链接（已验收 `f68e6b5`，kernel CI run `52438770108`） |
| T-M1-25 | XNU UFS/HFS+ 只读根卷内核胶水 | done | T-M1-13, T-M1-24 | UFSHCI/QMP PHY 只读块路径与 XNU HFS+ 只读挂载绑定 + host tests/CI（已验收 `e6273b4`，kernel CI run `52456949721`） |
| T-M1-26 | XNU USB DWC3/CDC-ECM 胶水与 UDP 5140 内核日志 | done | T-M1-14, T-M1-24 | HS PHY/事件/TRB/EP0/IOKit/DMA、运行时 MAC 注入、UDP 5140 日志通道 + host tests/CI（已验收 `cb8d22f`，kernel CI run `52469188788`） |
| T-M1-PRE-01 | 设备只读基线与 `device.lock.toml` 补全 | done | 设备连接 | 只读设备基线（已验收 `bf254e9`）；见第 7 节 |

### M1 Gate 追踪（ARCHITECTURE 第 10 节）

- [x] profiles + 子系统 manifest + bootargs 登记/校验规则落地（T-M1-01，验收 commit `0c49448`）
- [x] 驱动模块框架 + 主机测试 + kernel CI 编译/链接所有启用模块（T-M1-02，验收 commit `9da98ec`，CI run `52252872999`）
- [x] 自研引导链 `stage0`/`uefi`/`menu`/`darwin` 最小链路 + `tools/build boot` 确定性产物（T-M1-05～09，验收 commit `71cd8ef`/`8a9b3a5`/`aefddae`/`410e91b`/`7d28f36`）
- [x] `platform`/`cpu`/`storage`/`usb` 最小模块通过主机测试与 kernel CI 编译/链接（T-M1-10～14，验收 commit `32d5319`/`57317fe`/`61e2f94`/`eef349a`/`a01be3f`）
- 延期至 M2（2026-12-28 用户决策，非 M1 Gate）：最小 recovery 诊断载荷 init/网络/SSH（`T-M1-15`）；M1 保留 USB ECM + 内核日志 UDP 5140（T-M1-14）
- [x] 真机胶水任务线完成：`T-M1-23` 已验收（`dae4ac0`，引导镜像/ABL 入口）；`T-M1-24` 已验收（`f68e6b5`，kernel CI run `52438770108`）；`T-M1-25` 已验收（`e6273b4`，kernel CI run `52456949721`，UFS/HFS+ 只读挂载胶水）；`T-M1-26` 已验收（`cb8d22f`，kernel CI run `52469188788`，USB/ECM/UDP 5140 日志胶水）
- [ ] 真机 RAM 启动（`fastboot boot`，不写闪存）：自研引导链进入 XNU、8 核、RTC/时间、UFS+HFS+ 只读根卷、recovery/回退镜像可启动、无 panic（T-M1-35 裸机内核已验收；ADT CPU timebase/8 核修复 `2ba34b7`；retry-9 到达玫瑰 `XNU_START_ENTRY` 后定位并修复开源 start.s 32 MiB L2 块偏移布局 `1d515c6`；retry-10 镜像 `24e33504…` 待用户重进 fastboot 后执行）

---

## 5. M1 任务卡

### T-M1-01 — profiles/bootargs/子系统清单与校验规则

- **状态**：done（验收 commit `0c49448`）
- **依赖**：M0 Gate（`b89830e`）
- **目标**：建立 M1 配置真相：`boards/profiles/{daily,debug,recovery}.toml`、`boards/raphael/modules.toml`、M1 子系统 manifest，并把 schema/依赖/启动参数规则接入 `tools/check`。
- **范围**：
  - 新增 `boards/profiles/daily.toml`、`debug.toml`、`recovery.toml` 最小 schema：`schema_version = 1`、profile 名称/用途、已登记启动参数引用（M1 初始可为空）；不生成真实 XNU bootargs 字符串。
  - 新增 `boards/raphael/modules.toml` 最小 schema（profile → 启用模块集合；初始可为空或仅放 M0 `common/hello` 链接验证项）。
  - 新增 `kernel/subsystems/{core-kernel,platform,cpu,storage,usb}/manifest.toml`，按 `docs/ARCHITECTURE.md` A.2 最小字段：`schema_version`/`name`/`status`/`description`/`depends`/`modules`/`host_tests`（或 `protocol_tests`）/`device_smoke`/`boot_args`/`evidence`/`next_action`/`limits`；未实现的 M1 子系统状态为 `todo`/`porting`，不虚构证据。
  - `tools/check` 增加规则（并加可失败测试）：manifest/schema 缺字段或坏类型失败；`depends` 引用存在且依赖图无环；模块引用存在；boot-arg 全局唯一、`kind ∈ {daily,debug-only,diagnostic-temp}`、`owner` 存在、`source` 非空；profile 只能引用已登记 boot-arg；`daily` 禁止 `debug-only`/`diagnostic-temp`；未知 profile/arg 失败。
  - 更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md` 对应状态；不改 `docs/TASKS.md` 状态。
- **非目标**：不写驱动/内核/引导实现；不填无来源的真实启动参数或硬件数字；不提交私有输入/密钥。
- **验收**：
  - [x] `./tools/check` 全绿；新增测试能抓到重复 boot-arg、诊断参数进 daily、依赖环、缺 owner/source、坏 profile/manifest 等缺陷。
  - [x] `docs/STATUS.md` 已更新；无私有内容入库。
- **证据**：commit `0c49448`、`./tools/check` 输出（115 项主机测试全绿；新增 `tests/test_profiles_manifests.py` 16 项）、`boards/profiles/*.toml`、`boards/raphael/modules.toml`、`kernel/subsystems/{core-kernel,platform,cpu,storage,usb}/manifest.toml`。

### T-M1-02 — 驱动模块框架与主机测试/CI 扩展

- **状态**：done（验收 commit `9da98ec`）
- **依赖**：T-M1-01
- **目标**：把 M0 的 hello spike 升级为可扩展的外部驱动模块框架：`module.json` 校验、主机测试入口、macOS CI 按模块清单编译/链接并生成通用 manifest。
- **范围**：
  - 定义并文档化 `module.json` v1 契约（字段：`schema_version`/`name`/`subsystem`/`description`/`sources`/`include_dirs`/`depends`/`exports`/`tests`/`link_check` 等），兼容现有 `drivers/common/hello/module.json`；新增/更新 `drivers/README.md` 说明模块边界和命名规则。
  - `tools/check` 增加模块校验：名称唯一、subsystem manifest 存在、源码/导出头存在且在模块目录内、无路径穿越/绝对路径、依赖已声明且无环、未声明依赖引用失败；测试必须能在坏 fixture 上失败。
  - 新增 `tools/build drivers`（或等价子命令）：发现 `drivers/**/module.json`，编译并运行声明的 host tests（C/C++ 用 clang/gcc `-Wall -Wextra -Werror` 或明确记录的 flags，输出到 gitignored 目录；失败非零）；不访问网络/私有输入。
  - 更新 `.github/workflows/kernel.yml` 与 `kernel/manifest.py`/`tests/test_kernel_manifest.py`：从 `boards/raphael/modules.toml` + `module.json` 通用构建/链接启用模块（不再只硬编码 hello 路径），manifest 校验模块列表/hash/`link_check` marker；M1 阶段保留 hello 作为链接验证项，新增模块随任务加入。
  - 更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md` 状态。
- **非目标**：不实现真实硬件驱动；不引入 Kconfig/旧仓脚本/预编译对象；不修改已 pin 的 XNU 配置（DEVELOPMENT 问题不在此任务顺手改）。
- **验收**：
  - [x] `./tools/check` 全绿；`./tools/build drivers` 通过且失败 fixture 能返回非零。
  - [x] `kernel.yml` 手动 dispatch 成功，`kernel-manifest.json` 校验通过且含启用模块；报告 CI run ID、kernel sha256。
- **证据**：commit `9da98ec`、`./tools/check`（139 项主机测试全绿）、`./tools/build drivers`（`common/hello:hello_host` 1/1 通过）、kernel CI run `52252872999`（`vanilla-xnu-modules` 成功，host run `52252873063` 成功）、artifact `kernel-macho` 的 `kernel.macho` sha256 `ded2bcff92a008af2a7ad1c8e010f75b40dd5cd442fa8cc5ea30b9ed17982b64`（13,499,904 B，`modules_built/modules_linked=true`，hello marker found）。

### T-M1-03 — `power-policy` 可移植策略模块

- **状态**：done（验收 commit `3e4849b`，实现 `024bd77`）
- **依赖**：T-M1-02
- **目标**：实现 `drivers/protocol/power-policy` 纯逻辑模块，为 `platform` 提供 restart 类型、PON reset type/spare reason、halt/回退计划等可主机测试的策略。
- **范围**：
  - 新增 `drivers/protocol/power-policy/{module.json,README.md,src,include,tests}`；C11、无 MMIO/锁/IOKit/动态分配策略，带 SPDX 和来源注释。
  - 输入/常量只使用 `boards/raphael/board.toml` 与 `pins/linux-reference.toml` 已固定来源的事实；缺失的 PON reset type/spare reason/PS_HOLD 细节不得臆造，明确登记为待取证并只实现已证实映射。
  - host tests 覆盖：normal/bootloader/recovery 选择、非法/未知模式拒绝、PON reset type/spare reason 映射、halt/回退计划顺序；每个断言明确能抓到的错误。
  - 更新 `docs/STATUS.md`/`kernel/subsystems/platform/manifest.toml` 的对应说明；不改 `docs/TASKS.md` 状态。
- **非目标**：不写 SPMI/MMIO 胶水；不实现真实关机/重启；不新增 boot-arg/诊断开关。
- **验收**：
  - [x] `./tools/check` 与 `./tools/build drivers` 通过；新测试在错误映射/错误优先级上失败。
  - [x] README 列出每个常量的来源与未取证项。
- **证据**：实现 commit `024bd77`、来源补全 commit `3e4849b`；`./tools/check`（143 项主机测试全绿）、`./tools/build drivers`（2/2 模块通过，`protocol/power-policy:power_policy_host`）；`pins/linux-reference.toml` 新增 mainline `pm8941-pwrkey.c`/`qcom-pon.c`/`reboot-mode.c` 路径，`pm8941-pwrkey.c:116-128` 锁定 restart→HARD、halt→SHUTDOWN 语义，寄存器编码与 PS_HOLD 仍登记待取证。

### T-M1-04 — `tools/device` 只读骨架

- **状态**：done（验收 commit `43951a3`）
- **依赖**：M0 Gate
- **目标**：提供 M1 设备只读采集/观测入口：`state`、`preflight`、`logs`、`ssh`，可在无设备时安全失败，供 T-M1-PRE-01 与 T-M1-16 使用。
- **范围**：
  - 新增可执行 `tools/device`（Python，SPDX）：`state` 检测 fastboot/USB ECM SSH/离线状态；`preflight` 只读检查解锁/电量/当前 boot 与回退镜像记录/备份引用；`logs` 从 USB CDC-ECM UDP 5140 采集到绝对路径日志；`ssh -- <cmd>` USB 优先、Wi-Fi SSH（目标/身份路径由 CLI/环境/本机配置提供，不硬编码私有值）。
  - 严格只读：不实现 `ram-boot`/`flash-boot`/`erase`/`overlay`/`reboot`/`shot`；未实现子命令明确报错，不伪装成功。
  - 遵循红线：`fastboot getvar all` 输出重定向文件不接管道；不执行 `oem lock`/`fetch`；日志输出路径绝对化（避免 chdir 后写错）；命令有超时并给出恢复提示。
  - 新增 `tests/test_device_tool.py`：用本地 mock fastboot/ssh/网络 fixture 覆盖状态分支、preflight 失败聚合、日志绝对路径、SSH 回退、无设备/超时失败；不访问真机/网络、不依赖私有输入。
  - 更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md` 状态。
- **非目标**：不写手机闪存、不改设备状态；不提交私钥/真实地址/MAC/序列号；不实现设备截图（归后续显示阶段）。
- **验收**：
  - [x] `./tools/check` 全绿；`tools/device --help` 及各只读子命令在无设备时给出清晰非零/状态输出。
  - [x] 测试能抓到管道化 getvar、相对日志路径、SSH 回退顺序错误、私有默认路径泄漏等缺陷。
- **证据**：commit `43951a3`；`./tools/check`（164 项主机测试全绿，新增 `tests/test_device_tool.py` 21 项）；无设备实测 `state: offline`、`preflight` 聚合 3 项失败返回 1、未实现子命令明确非零拒绝；真机 fastboot/ECM UDP 5140/SSH 留待 `T-M1-PRE-01`/`T-M1-16`。

### T-M1-05 — Boot 交接契约与 `boot/menu` 选择器

- **状态**：done（验收 commit `71cd8ef`）
- **依赖**：T-M1-01
- **目标**：为自研引导链定义共享 ABI/交接契约，并实现由 profile/子系统配置驱动的 `boot/menu` 启动选择逻辑（主机可测，不依赖真机）。
- **范围**：
  - 在 `boot/common/include/`（若新增目录同步更新 `docs/ARCHITECTURE.md` 目标目录树）定义 freestanding C 契约头：引导请求/一次性启动请求、boot entry/profile、内存图交接结构、bootargs/配置传递、ADT 位置/大小、结果/错误码、版本/对齐与编译期断言。
  - 新增 `boot/README.md` 说明 stage0→UEFI→menu→DarwinLoader→内核数据流和所有权边界。
  - `boot/menu/` 最小配置/选择器：默认 profile、一次性启动请求最高优先级、recovery/回退顺序、无效/未知 profile 明确失败；配置从 `boards/profiles/` 生成或由 host 工具提供，不复制板级常量。
  - 新增 host 测试（C11，可独立编译）：优先级矩阵、默认/回退顺序、空配置/重复 entry/未知 profile/坏版本失败；测试必须能抓到错误优先级或静默 fallback。
  - 更新 `docs/STATUS.md`；不改 `docs/TASKS.md` 状态。
- **非目标**：不实现 stage0/UEFI/darwin 具体入口（T-M1-06～08）；不改 `boot/pack` 现有格式；不引入上游引导代码。
- **验收**：
  - [x] 共享头在 host 编译通过（含 C11 `-Wall -Wextra -Werror`）；`./tools/check` 全绿。
  - [x] 菜单测试覆盖所有负例；无魔法延迟/重试。
- **证据**：commit `71cd8ef`；`./tools/check`（177 项主机测试全绿，新增 `tests/test_boot_menu.py` 13 项）、`./boot/menu/run_tests.sh`（`boot_menu_host: PASS`）；契约头 `boot/common/include/raphael_boot_contract.h`、`boot/menu/` 选择器与确定性配置生成器；无上游引导代码。

### T-M1-06 — `boot/stage0` 最小入口

- **状态**：done（验收 commit `8a9b3a5`）
- **依赖**：T-M1-05
- **目标**：实现 ABL 装载的自研早期入口 stage0：解析一次性启动请求/选择下一阶段，按契约交接给自研 UEFI 最小环境。
- **范围**：
  - `boot/stage0/` 源码/头/README：入口、严格边界检查、启动请求解析、内存图/交接参数构造、跳转到下一阶段入口；纯逻辑与 arch/asm 入口分层，便于 host 测试。
  - freestanding 实现，不依赖 libc/OS；不复制/引用上游 Aloha/UniXNU/DarwinBoot 代码。
  - 提供可重复的交叉编译方式（host clang `--target=aarch64-none-elf -ffreestanding` 或明确记录的等价 flags）产出对象/binary 到 gitignored 输出；不提交预编译二进制。
  - host tests 覆盖：请求优先级、坏载荷/越界拒绝、交接结构字段/版本、失败不静默跳转；真机行为留待 T-M1-09/T-M1-16。
  - 更新 `docs/STATUS.md`/`pins` 如需补充参考规范（不 pin 上游代码）；不改 `docs/TASKS.md`。
- **非目标**：不做 UEFI 文件系统/块设备/显示；不做内核入口/jump；不写设备闪存。
- **验收**：
  - [x] 交叉编译命令成功；host tests 通过；`./tools/check` 全绿。
  - [x] 测试能抓到请求优先级错误、越界/坏载荷接受、交接版本不检查等缺陷。
- **证据**：commit `8a9b3a5`（CI 可移植性修复 `6a67d72`：纯 Python `elf2bin.py` 移除 objcopy 依赖，`./tools/check` 226 项通过、`host.yml` run `52283714508` 成功）；`./tools/check`（186 项主机测试全绿，新增 `tests/test_boot_stage0.py` 9 项）、`./boot/stage0/run_tests.sh`（`stage0_host: PASS`）、`./boot/stage0/build.sh`（aarch64-none-elf 交叉编译成功，双次字节一致，`raphael_stage0.bin` sha256 `28235d658abe7b64cbbc75cf19ce69ad36ddc4113091f6f6dcd8c3586e5a3d32`，产物仅 gitignored `artifacts/boot-stage0/`）。

### T-M1-07 — `boot/uefi` 最小环境

- **状态**：done（验收 commit `aefddae`）
- **依赖**：T-M1-05
- **目标**：实现自研最小 UEFI-like 启动环境，支撑 M1 引导链：内存图、设备路径、块设备抽象、FAT 只读文件加载、最小运行时/按键/控制台。
- **范围**：
  - `boot/uefi/` 源码/头/README：freestanding 基础运行时、内存图构建/查询、设备路径/句柄最小模型、块设备接口、FAT16/32 只读解析与文件加载、最小控制台/按键/定时器（满足 menu/恢复选择与日志需要）。
  - 块设备后端按 `board.toml`/固定 Linux 来源实现或留出有来源的最小适配；不得硬编码板级地址/时序，未知细节登记待取证；不依赖完整 EDK2/上游 UEFI 实现。
  - host tests：内存图合并/越界、设备路径解析、FAT 目录/链读取/坏镜像/截断、块设备错误传播；提供合成 FAT fixture。
  - 交叉编译产出对象/binary 到 gitignored 输出；不提交预编译二进制。更新 `docs/STATUS.md`；不改 `docs/TASKS.md`。
- **非目标**：不实现完整 UEFI Shell/网络/OS loader 协议；不做显示面板驱动（除非 M1 菜单最小输入必需且已单独立项说明）；不实现内核驱动。
- **验收**：
  - [x] 交叉编译成功；host tests 通过；`./tools/check` 全绿。
  - [x] 测试能抓到坏 FAT/越界读/内存页错误/错误指针泄漏等缺陷。
- **证据**：commit `aefddae`；`./tools/check`（193 项主机测试全绿，新增 `tests/test_boot_uefi.py` 7 项）、`./boot/uefi/run_tests.sh`（`uefi_host: PASS`）、`./boot/uefi/build.sh`（aarch64-none-elf 交叉编译成功、双次字节一致且无未定义符号，`raphael_uefi.o` sha256 `734c1291b3d284bb9b3d8feeeb55b6e16375f867130bef92c7c82a7776929ee1`，产物仅 gitignored `artifacts/boot-uefi/`）；硬件 UFS/定时器/按键/控制台后端待来源接入。

### T-M1-08 — `boot/darwin` 最小交接

- **状态**：done（验收 commit `410e91b`）
- **依赖**：T-M1-05
- **目标**：实现自研 DarwinLoader/DarwinBoot 最小交接：按 profile/子系统登记组装 bootargs、构造内存交接、传递 ADT、跳转到 XNU 入口。
- **范围**：
  - `boot/darwin/` 源码/头/README：确定性 bootargs 组装（顺序、转义/引号、去重规则按契约）、profile/一次性请求选择、内存图/保留区交接、ADT 基址/大小/校验传递、XNU 入口跳转封装。
  - 只消费登记过的 boot-arg/配置，不发明诊断开关；参数顺序/编码固定并由测试锁定；不含硬件重试/延迟启发式。
  - 新逻辑纯函数化并 host tests：正常/空/重复/非法字符/未知 profile/坏 ADT 指针或长度/内存重叠失败；freestanding 编译；不提交二进制。
  - 更新 `docs/STATUS.md`；不改 `docs/TASKS.md`。
- **非目标**：不改 XNU 内核/补丁；不实现 UEFI 内存/块设备；不在本任务做真机启动（T-M1-09/T-M1-16）。
- **验收**：
  - [x] host tests 通过，交叉编译成功；`./tools/check` 全绿。
  - [x] bootargs 输出与 profile/manifest 组合可复现；未知参数拒绝；测试能抓到转义/顺序/长度缺陷。
- **证据**：commit `410e91b`；`./tools/check`（204 项主机测试全绿，新增 `tests/test_boot_darwin.py` 11 项）、`./boot/darwin/run_tests.sh`（`darwin_host: PASS`）、`./boot/darwin/build.sh`（aarch64-none-elf 交叉编译双次一致、无未定义符号，`raphael_darwin.o` sha256 `40cfed1a65d4bcd1a011872b3a28c64cdcc0e8fa85eb43b115bebb6668af0bda`，产物仅 gitignored `artifacts/boot-darwin/`）、`boot/darwin/config.py generate`（确定性）；XNU `boot_args`/内核适配留待内核集成阶段。

### T-M1-09 — `tools/build boot` 与引导链集成打包

- **状态**：done（验收 commit `7d28f36`）
- **依赖**：T-M1-06, T-M1-07, T-M1-08
- **目标**：把自研引导链组件、内核、ADT、profile bootargs 集成为确定性 Android boot v2 镜像与 manifest，供 RAM 启动使用。
- **范围**：
  - `tools/build boot` 子命令：输入 kernel artifact、stage0/UEFI/DarwinLoader 产物、`boot/adt` 生成结果、profile + 子系统 bootargs；调用 `boot/pack` 打包；输出到 `--output`/gitignored `artifacts/`；不在仓库保存 Apple 文件或私有输入。
  - 生成 `boot-manifest.json`（或等价）：commit、profile、board hash、kernel sha256/大小、ADT sha256/大小、各引导组件 sha256、bootargs 数组、启用模块 hash、构建环境与时间策略；输出文件名确定性。
  - 前置校验失败即停：缺输入、profile/客户端不匹配、未知 boot-arg、ADT 校验失败、镜像超出 board `boot_size_bytes`、私有文件误入仓库路径。
  - host tests（不依赖私有输入）：合成 kernel/ADT/payload fixture 双构建字节一致、manifest 字段校验、缺输入/坏 ADT/超尺寸/未知 profile 失败；本机有私有 ADT/kernel artifact 时可做本地 smoke（不打印私有内容，产物不入库）。
  - 更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md`。
- **非目标**：不执行 `fastboot`/不写闪存；不构建完整 rootfs/发布包；不改 `boot/pack` 兼容旧格式。
- **验收**：
  - [x] `./tools/check` 全绿；host tests 通过；两次构建同输入 sha256 一致。
  - [x] `boot-manifest.json` 校验通过；无私有/敏感内容入库。
- **证据**：commit `7d28f36`；`./tools/check`（212 项主机测试全绿，新增 `tests/test_boot_integrate.py` 8 项）；`boot/integrate.py` + `tools/build boot`；本机私有 ADT/kernel artifact smoke 双构建字节一致，`boot-raphael-daily-0.1.0.img` 13,725,696 B sha256 `652aa1d683ae52b39710658e8b2c793ac6a2453b9abde935b055bab2237f9215`、manifest sha256 `24e494f1…`、`boot/pack validate` OK；产物仅 gitignored `artifacts/boot/daily/`，证据 `调试记录/2026-12-28-boot-integrate-smoke/`；load addresses/AVB/真机 RAM 启动留待 T-M1-16。

### T-M1-10 — `platform`：SPMI/PMIC/PON/RTC 最小驱动

- **状态**：done（验收 commit `32d5319`）
- **依赖**：T-M1-02, T-M1-03
- **目标**：实现 M1 platform 最小驱动与 platform 语义接口：SPMI/PMIC 访问、PON/RTC/restart 语义；复用 `power-policy`，保证其它模块不直接写 PON/PS_HOLD。
- **范围**：
  - 在 `drivers/soc/sm8150/` 与/或 `drivers/board/raphael/` 新增模块（`module.json`/源码/README/tests），依赖 `drivers/protocol/power-policy` 与 `drivers/common/include/` 公开头；寄存器/常量全部来自 `board.toml`/固定 Linux pin 并注明行号。
  - 实现 `platform_reboot(mode)`/`platform_poweroff()`/`platform_halt()`/`platform_rtc_get/set()` 及受白名单约束的 SPMI read/write 最小语义；PON 只允许 platform 模块写。
  - 未取证的 reset type/spare reason/PS_HOLD/充电语义不得硬填；README/STATUS 记录待取证；不写真关机 workaround。
  - host tests 覆盖可移植编码/状态/错误路径；`kernel.yml` 编译并链接模块；manifest 登记模块与测试。
  - 更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`/`kernel/subsystems/platform/manifest.toml`；不改 `docs/TASKS.md`。
- **非目标**：不实现充电/电量计完整策略（M2）；不实现时钟（T-M1-11）与 CPU/存储/USB；不新增诊断 boot-arg。
- **验收**：
  - [x] `./tools/check`、`./tools/build drivers` 通过；kernel CI 成功且 manifest 含 platform 模块/符号。
  - [x] host tests 能抓到未授权 PON 写入、错误 mode 映射、RTC 边界/错误传播等缺陷。
- **证据**：commit `32d5319`；`./tools/check`（223 项主机测试全绿，新增 `tests/test_platform_driver.py` 9 项）、`./tools/build drivers` 3/3 通过（`soc/sm8150/platform:sm8150_platform_host`）；macOS kernel CI run `52282925075` 成功（`vanilla-xnu-modules`，host run `52283714508` 成功），`kernel.macho` sha256 `db5475a49ed1adc8aae220f9aa2fc8b0808c65782c8f0007fb1050ca9dc2445d`（13,500,304 B，`modules_built/modules_linked=true`，hello/power_policy/sm8150_platform marker 全部命中）；真机 PON/RTC 证据归 T-M1-16。

### T-M1-11 — `platform`：最小时钟/RPMh

- **状态**：done（验收 commit `57317fe`）
- **依赖**：T-M1-10
- **目标**：提供 M1 UFS/USB/CPU bring-up 所需的最小时钟与 RPMh resource/vote 模块，数据有来源、可主机测试、可在 kernel CI 链接。
- **范围**：
  - 新增 clock/RPMh 最小模块（`module.json`/源码/README/tests），资源/寄存器/时钟名全部来自 `board.toml`/固定 Linux pin；不复制常量、不写魔法延迟。
  - 实现最小 enable/rate/vote 接口与错误传播，供 storage/usb/cpu 模块调用；未确认的时钟/电压域只记录待取证，不伪造。
  - host tests 覆盖映射/参数校验/错误路径/资源释放（如适用）；kernel CI 编译链接。
  - 若发现 GCC 与 RPMh 任一超出单任务范围，停下报告主控拆分，不硬塞。
  - 更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`/platform manifest；不改 `docs/TASKS.md`。
- **非目标**：不实现完整时钟树/DVFS/温控/显示或 GPU 时钟；不新增无来源设备树属性。
- **验收**：
  - [x] `./tools/check`、`./tools/build drivers` 通过；kernel CI 成功且 manifest 含新模块。
  - [x] README/STATUS 列明来源与未取证资源。
- **证据**：commit `57317fe`；`./tools/check`（240 项主机测试全绿，新增 `tests/test_clock_rpmh_driver.py` 14 项含 6 个 mutation）、`./tools/build drivers` 4/4 通过（`soc/sm8150/clock-rpmh:sm8150_clock_rpmh_host`）；macOS kernel CI 手动 dispatch run `52292824571` 成功（首次 push run `52290304586` 被平台取消，无失败日志），host CI run `52290304777` 成功，`kernel.macho` sha256 `fd7b4df8638624d207e7807495f77edab5656ef82a5212967a7be68827bcf39a`（13,500,568 B，`modules_built/modules_linked=true`，hello/power_policy/sm8150_platform/sm8150_clock_rpmh 四个 marker 全部命中）。

### T-M1-12 — `cpu`：PSCI 8 核 bring-up

- **状态**：done（验收 commit `61e2f94`）
- **依赖**：T-M1-10, T-M1-11
- **目标**：实现 SM8150/raphael 的 PSCI 8 核启动与拓扑最小支持，接入 platform 最小环境。
- **范围**：
  - 新增 CPU 模块（`module.json`/源码/README/tests），实现 PSCI 调用封装/CPU_ON/拓扑（MPIDR/affinity/核数）与启动序列；来源写入 README，缺失值登记待取证。
  - 最小 cpufreq/DVFS 仅在来源与最小安全路径明确时纳入；否则登记后续任务，不硬填频率表。
  - host tests 覆盖 PSCI 编码/拓扑映射/参数校验/非法核号拒绝；kernel CI 编译链接；与 platform/clock 依赖在 manifest 声明且无环。
  - 更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`/`kernel/subsystems/cpu/manifest.toml`；不改 `docs/TASKS.md`。
- **非目标**：不做 thermal/能效策略/完整 cpufreq governor；不做真机验证（T-M1-16）。
- **验收**：
  - [x] `./tools/check`、`./tools/build drivers` 通过；kernel CI 成功且 manifest 含 CPU 模块。
  - [x] 测试能抓到拓扑/亲和性映射错误或非法核号启动。
- **证据**：commit `61e2f94`；`./tools/check`（254 项主机测试全绿，新增 `tests/test_cpu_driver.py` 14 项含 6 个 mutation）、`./tools/build drivers` 5/5 通过（`soc/sm8150/cpu:sm8150_cpu_host`）；macOS kernel CI run `52298523161` 成功（`vanilla-xnu-modules`，host CI run `52298522946` 成功），`kernel.macho` sha256 `8d007ab2b08faa6dfefd707b00b36f0761945118842a9c21613ae447e99a1df9`（13,500,792 B，`modules_built/modules_linked=true`，hello/power_policy/sm8150_clock_rpmh/sm8150_platform/sm8150_cpu 五个 marker 全部命中）；真机 8 核证据归 T-M1-16。

### T-M1-13 — `storage`：UFS + HFS+ 只读根卷

- **状态**：done（验收 commit `eef349a`）
- **依赖**：T-M1-10, T-M1-11
- **目标**：实现 M1 最小 UFS 块设备驱动并将 `userdata` HFS+ 根卷只读挂载（复用 XNU 现有 HFS+ 实现，不重写文件系统）。
- **范围**：
  - 新增 UFS 模块（`drivers/soc/sm8150/ufs/` 或按架构落位）：控制器最小初始化、块读写（只读路径优先）、分区/LBA 几何从 `board.toml` 读取并校验，不复制常量；写路径默认拒绝/只读锁定。
  - 复用 XNU HFS+ 代码完成只读根卷挂载与 `root_fs` 约束验证；不写自定义文件系统解析器替代 XNU。
  - host tests 覆盖几何校验、越界/非法分区拒绝、只读保护、错误传播；kernel CI 编译链接。
  - 更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`/`kernel/subsystems/storage/manifest.toml`；不改 `docs/TASKS.md`。
- **非目标**：不实现写/flush/durability/恢复 journal（后续）；不构建完整 rootfs 镜像（M2）；不碰 boot 以外分区。
- **验收**：
  - [x] `./tools/check`、`./tools/build drivers` 通过；kernel CI 成功且 manifest 含 storage 模块。
  - [x] 测试能抓到越界 LBA、写保护绕过、错误块大小/几何问题。
- **证据**：commit `eef349a`；`./tools/check`（268 项主机测试全绿，新增 `tests/test_ufs_driver.py` 14 项含 8 个 mutation）、`./tools/build drivers` 6/6 通过（`soc/sm8150/ufs:sm8150_ufs_host`）；macOS kernel CI 手动 dispatch run `52307900697` 成功（首次 push run `52305303656` 被平台取消），host CI run `52305303689` 成功，`kernel.macho` sha256 `200782ca4f4f7286a2ee9030370e6b88d310217bc1aa1c49c6e30e0fe8013052`（13,517,392 B，`modules_built/modules_linked=true`，6 个模块 marker 全部命中）；真机只读挂载证据归 T-M1-16。

### T-M1-14 — `usb`：DWC3 device + CDC-ECM + 内核日志 UDP

- **状态**：done（验收 commit `a01be3f`）
- **依赖**：T-M1-10, T-M1-11
- **目标**：实现 M1 最小 USB DWC3 device + CDC-ECM 链路与内核日志 UDP 5140 传输，为日志采集与 T-M1-15 SSH 提供网络通道。
- **范围**：
  - 新增 DWC3 device/PHY/时钟适配与 CDC-ECM gadget 模块（按架构落位），控制器基址/速度/PHY/外设配置来自 `board.toml`/固定 Linux pin。
  - 实现主机 `192.168.7.1`/手机 `192.168.7.2` 的 ECM 链路及内核日志 UDP 5140 发送/最小接收配置（仅按项目文档；不硬编码真实 MAC/密钥，使用可溯源本机地址策略或私有 lock 运行时注入）。
  - 协议/描述符/日志封包等可移植部分加 host tests（描述符边界、ECM 帧、日志包长度/截断/错误传播）；kernel CI 编译链接。
  - 更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`/`kernel/subsystems/usb/manifest.toml`；不改 `docs/TASKS.md`。
- **非目标**：不实现 SSH server（T-M1-15）；不做 USB host/mass storage/Wi-Fi；不写无来源重试/延时。
- **验收**：
  - [x] `./tools/check`、`./tools/build drivers` 通过；kernel CI 成功且 manifest 含 usb 模块。
  - [x] 测试能抓到描述符长度错误、ECM 帧边界/对齐错误、日志包截断/越界问题。
- **证据**：commit `a01be3f`；`./tools/check`（280 项主机测试全绿，新增 `tests/test_usb_driver.py` 12 项含 18 个 mutation）、`./tools/build drivers` 7/7 通过（`soc/sm8150/usb:sm8150_usb_host`）；macOS kernel CI run `52317516075` 成功（`vanilla-xnu-modules`，host CI run `52317516074` 成功），`kernel.macho` sha256 `c61674fd61ffbd70cb48dda10f573bb66e0da6c97657b109ac6916139c3d04c0`（13,501,720 B，`modules_built/modules_linked=true`，7 个模块 marker 全部命中）；真机枚举/UDP 5140 证据归 T-M1-16。

### T-M1-15 — M1 最小 recovery 诊断载荷（init/网络/SSH）

- **状态**：blocked（延期至 M2；用户 2026-12-28 决策：SSH/recovery 用户态载荷移至 M2，不阻塞 M1 Gate；M2 由 `T-M2-01` → `T-M2-02` 接续，主机/CI 载荷已在 `T-M2-02`（`a8d7159`/`e586fd6`）验收，真机 SSH 验证留 `T-M2-16`）
- **阻塞事实**：
  - recovery 载荷目标运行 ABI 与启动注入路径未定义：当前 `boot/integrate.py` 的 ramdisk 是引导组件 tar，`T-M1-13` 只提供可移植只读根卷与 `mount_hfsplus_root` 回调契约，XNU 侧 rootfs/ramdisk 挂载、`init` 执行与签名/AMFI 路径尚未落地（原规划归 M2）。
  - 若目标为 iOS/Darwin 用户态 sshd：需 macOS/iOS SDK、libSystem/dyld/arm64e 签名链路与对应 CI，现有 `pins/tooling.toml`/`pins/xnu.toml` 无此工具链；若改走 Linux initramfs 需新增 Linux 内核/启动路径与 ADR，偏离当前 XNU/iOS 主架构。
  - 候选 Dropbear 2024.86 仅完成 `git ls-remote` 线索核验，未写入 pin/未构建。
- **决策（2026-12-28）**：用户选择将 SSH/recovery 用户态载荷延后到 M2，不阻塞 M1 Gate；M1 Gate 仅保留 USB ECM + 内核日志 UDP 5140。M2 重新拆卡时需先补 ADR/契约（目标 ABI、payload 格式、init/rootfs 注入、网络/DNS/日志、公钥输入约定）并锁定 sshd 上游源码与构建链。
- **依赖**：T-M1-13, T-M1-14
- **目标**：提供最小 recovery 诊断载荷，使 M1 Gate 可在 RAM 启动后经 USB ECM 完成日志采集与 SSH 观测；不构建完整 iOS 根文件系统。
- **范围**：
  - 在 `image/recovery/`（如与架构目标不同需同步更新 `docs/ARCHITECTURE.md`）新增最小 recovery 载荷构建：`init`、网络配置（192.168.7.2/24 + 默认路由/DNS 最小配置）、ssh server 与日志通道；输出确定性镜像/目录 + manifest 到 gitignored 产物目录。
  - sshd 必须从固定 pin 源码构建（如需新增上游来源，更新 `pins/*.toml` 并核验 commit/hash/许可/`Origin`）或使用可溯源的系统/项目源码；禁止来源不明的预编译二进制/旧仓脚本。
  - 用户公钥/身份文件只放 gitignored 本机输入，不写入仓库/日志；脚本幂等、日志轻量。
  - host tests 覆盖构建确定性、配置/脚本校验、缺输入/坏 pin/私有内容检测；不依赖私有输入或网络。
  - 如 rootfs/SSH 范围在单任务内过大，执行会话立即停下报告主控拆成“最小载荷构建”和“网络+SSH”子任务。
  - 更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md`。
- **非目标**：不构建完整 iOS 18 base rootfs/launchd/SpringBoard（M2）；不做 overlay 安装/回滚；不写手机闪存。
- **验收**：
  - `./tools/check` 全绿；host tests 通过；构建产物/清单可重复且无私有文件/密钥入库。
  - 如本机可构建，记录产物 sha256（产物不入库）；真机 SSH/log 验证归 T-M1-16。
- **证据**：验收后由主控回填 commit/测试输出/产物哈希。

### T-M1-16 — M1 RAM 启动冒烟与 Gate 证据

- **状态**：doing（2026-12-31 用户授权有界 RAM-only 闭环；T-M1-35 已验收 `245a1e9`；retry-9 到达开源 start.s 玫瑰 `XNU_START_ENTRY` 后停在 arm_init 前（boot+6.83 s 起稳定玫瑰，无蓝/bringup/故障页/UDP/USB），根因=start.s 16K L2 32 MiB block 映射要求 kernel_base 与 kernel_text_vmaddr 块内偏移一致，旧布局 0x90000 vs 0x1004000 不一致；`boot/device/layout.py`+`boot/integrate.py` 修复 `1d515c6`（padding 0xF84000、kernel_base 0x81004000、xnu_virt_base 0xfffffe0006000000、top 0x81d5c000；镜像 5,718,016 B `24e33504…` 双构建一致/manifest errors=[]）；retry-10 已就绪，等用户按电源+音量下 10–15 s 从玫瑰 halt 重进 fastboot；retry-8 使用 T-M1-34 镜像 `bf0ca5bd…`（kernel `10fd7006…`/chain `dcc1f1cc…`/FDT `12e9f21d…`/ADT 注入 `c0e1759d…`）单次 RAM-only `fastboot boot`：fastboot `Sending OKAY 0.140s`/`Booting OKAY 0.136s`（0.281s）；30fps 摄像头 840 帧：+6.32~6.42s 白屏→+6.42~7.07s 整屏白 `BOOT_ENTRY`→+7.12~7.84s 白→玫瑰过渡→+8.17s 起稳定玫瑰（ROI mean≈[255.6,0,166]/post-run median≈[255,0,157]，R 饱和/G=0/B≈0.67R，匹配 BGRX `XNU_START_ENTRY` #ff0080，排除洋红/橙/蓝）；持续 >2.4min 无蓝 `XNU_BOOT_ARGS`/无 bringup 色/无 12×20 故障页（`decode-stage-fault.py` 四向 bad magic）；UDP 5140 0 包、无新 USB（无 `0525:a4a1`/无旧 iOS 重枚举）、设备当前 offline/fastboot absent、玫瑰 halt 需用户长按电源+音量下 10–15s；未写闪存、rollback index 未变、临时 NM profile 已删；证据 `../调试记录/2026-12-30-m1-ram-smoke/retry-8/`、提交 `9f96459`；静态反汇编确认 `_raphael_start` 后 `__start` → KDK `start_first_cpu`（`0xfffffe000728005c`）→ 建立 bootstrap 页表后于 `0xfffffe0007280318` `movz x0,#0xc100,lsl #16` + `0xfffffe000728031c` `hvc #0` + `cbnz x0,.` 自旋，即 `pac_asm.h` `PAC_INIT_KEY_STATE`（VMAPPLE `HAS_PARAVIRTUALIZED_PAC`）调用 Apple VMAPPLE EL2 PAC 服务；SM8150 裸机无该 EL2 服务，且 VMAPPLE 的 `cswitch.s`/`machine_routines_apple.c` 等后续也含同类 HVC，故 VMAPPLE KDK 内核在本机结构性不可启动；需 T-M1-35 切换裸机 RAPHAEL 机器配置/去 KDK 后 retry-9；SSH 延后至 M2）
- **依赖**：T-M1-04, T-M1-09, T-M1-10, T-M1-11, T-M1-12, T-M1-13, T-M1-14, T-M1-23, T-M1-24, T-M1-25, T-M1-26, T-M1-PRE-01（SSH/T-M1-15 已移出 M1 Gate）
- **目标**：在真机上用 `fastboot boot` 临时启动完成 M1 Gate 验证并归档证据：自研引导链进入 XNU 内核日志、USB 日志/UDP 5140、8 核、RTC/时间、UFS+HFS+ 只读根卷、recovery/回退镜像可启动、无 panic；SSH 验证移至 M2。
- **范围**：
  - 先做 `tools/device preflight` 与只读基线，记录当前持久 boot/回退镜像/备份引用；使用 `fastboot boot <image>` 临时启动，**不写闪存**；不执行 `oem lock`/`fetch`。
  - 一次只变一个变量；每轮先写假设、预期判决、停止条件与回退镜像；失败先分类再下一步，不连续盲刷；按需要加载救砖流程。
  - 用 `tools/device logs` 抓 UDP 5140（SSH 验收延后至 M2）；摄像头单帧抓拍仅在需要时使用（默认不常驻）。
  - 证据归档到 `调试记录/<YYYY-MM-DD>-m1-ram-smoke/`：`README.md`/`结论.md`、脱敏 `commands.txt`、`logs/`、`evidence.json`（含镜像/内核/ADT/bootargs sha256 与检查项）；大文件不入库。
  - 更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md`。
- **非目标**：不做持久 `fastboot flash`/overlay 安装/正式 release（需后续显式用户确认与 L6 流程）；不做完整 UI/Safari/Wi-Fi/BT。
- **验收**：
  - M1 Gate 追踪各项有对应日志/`evidence.json` 证据（SSH 延后至 M2）；recovery/回退镜像经 RAM 启动验证可恢复；无 panic/崩溃循环。
  - 报告镜像/内核/ADT/bootargs sha256、CI run ID、证据路径与未测项。
- **证据**：前置真机胶水 T-M1-23～26 已全部验收；待用户确认后执行 RAM 启动并回填 commit/证据路径。

### T-M1-17 — 引导链主机端到端集成与 stage0 payload 生成

- **状态**：done（验收 commit `2e4f63f`）
- **依赖**：T-M1-05, T-M1-06, T-M1-08, T-M1-09
- **目标**：把已实现的 `boot/stage0`、`boot/menu`、`boot/darwin`、`boot/integrate.py` 在主机侧串成可验证的端到端流程：生成合法 stage0 payload，模拟 stage0 解析→menu 选择→darwin bootargs/handoff→XNU 入口 mock，并纳入 `tools/build boot`/测试，提前暴露各阶段契约缺口（不依赖真机/私有输入）。
- **范围**：
  - 新增 stage0 payload 生成器（Python 或按现有工具风格）：从 `boot/common/include/raphael_boot_contract.h` 契约构造确定性 payload header + region 表（magic/format_version/header_size/total_size/flags/next_entry/adt_base/adt_size/request/region_count/reserved），支持 NONE/PROFILE 一次性请求、ADT region 与资源边界校验；拒绝 malformed/越界输入。
  - 新增 host 端端到端测试（独立 C11 harness 或 Python+编译 C 组件）：用合成 ADT/内存图/内核入口，串行调用 stage0 `raphael_stage0_prepare/enter`（或等价 C 入口逻辑）、menu 选择器、darwin `raphael_darwin_prepare/enter`，验证最终 handoff/bootargs/entry 传参、profile 优先级与未知 profile 显式失败、所有失败路径不触发后续跳转且不改输出；覆盖最大 region 数量、边界、对齐、版本、重复/坏参数等负例。
  - 扩展 `boot/integrate.py`/`tools/build boot`（如适用）：将生成的 stage0 payload 作为确定性 ramdisk 组件（或在 manifest 记录 payload sha256/config 关联），保持双构建字节一致与现有 `boot-manifest.json` schema/manifest 校验兼容；不改变已验收私有输入策略。
  - 新增/更新 host tests，测试必须能失败（mutation/negative fixtures 证明 payload/传递错误会被抓到）；更新 `boot/README.md`、`docs/STATUS.md`、`docs/SUBSYSTEMS.md`（如适用）；不改 `docs/TASKS.md`。
- **非目标**：不实现真机 UEFI/硬件后端、不写设备闪存、不做 XNU 内核补丁/boot_args 桥接（后续真机胶水任务）、不引入上游引导代码或私有输入。
- **验收**：
  - [x] `./tools/check` 全绿；新增端到端 host 测试通过且负例/mutation 能失败。
  - [x] stage0 payload 生成确定性（同输入字节一致），与 `boot/stage0` 解析逻辑/契约一致，纳入 `boot/integrate.py`/`tools/build boot` 验证。
  - [x] 文档记录端到端数据流、已知未接入项（真机后端/XNU glue）与证据。
- **证据**：commit `2e4f63f`；`./tools/check`（292 项主机测试全绿，新增 `tests/test_boot_e2e.py` 12 项）、`./boot/e2e/run_tests.sh`（`e2e_host: PASS`）、payload 双次生成 168 B sha256 `13c5d3f1f3cfbb47f44d38c16b30140fef2ad8335f29e98cb718efef9fec4029`、`boot/integrate.py` ramdisk/manifest 纳入 `stage0_payload` 并交叉校验；占位布局为 host 合成 fixture，非真机事实。

### T-M1-18 — DarwinLoader → XNU `boot_args` 映射与入口 ABI 适配

- **状态**：done（验收 commit `925070e`）
- **依赖**：T-M1-08, T-M1-17
- **目标**：基于固定 pin 的 `xnu-11215.81.4` 源码逐行确认 arm64 入口寄存器约定与 `boot_args` 结构布局，在 `boot/darwin` 实现可移植映射：由共享 handoff/bootargs/ADT/内存图构造 Apple `boot_args`（或明确的最小兼容子集）并按 XNU 入口 ABI 传递；host 可测，不含真机执行。
- **范围**：
  - 从 `pins/xnu.toml` 固定 commit 获取并标注相关 XNU 头文件/汇编入口的文件路径与行号（例如 arm64 启动入口、`boot_args`/`boot_args_arm64`/设备树/命令行字段定义）；所有偏移/常量必须来源化，无法确认的字段登记待取证，不猜偏移；必要时在 `pins/xnu.toml` 或 boot 文档记录引用方式，不复制 XNU 源码进仓。
  - 在 `boot/darwin` 增加映射/布局模块（freestanding C11）：校验 handoff/config/ADT/内核入口/内存范围/长度上限，确定性填充 `boot_args` 字段并生成/更新入口参数；保留 `T-M1-08` staging ABI 兼容或明确替换并更新测试/文档，不引入未登记 boot-arg/诊断开关/重试延迟。
  - 更新 `boot/darwin/arch/aarch64/jump.S` 入口跳转约定为 XNU 所需寄存器 ABI（若源码证据明确），或提供独立 wrapper；host tests 覆盖布局偏移/对齐/字节序/字段指针与长度/容量不足/越界/坏输入/失败不改输出；提供 mutation/negative fixtures 证明测试能失败；保持 aarch64-none-elf 交叉编译与现有测试通过。
  - 不改 XNU 源码/补丁（内核侧适配另立任务），不实现驱动胶水/真机验证；更新 `boot/README.md`、`boot/darwin/README.md`、`docs/STATUS.md`、`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md`。
- **非目标**：不修改 `kernel/patches/` 或构建 XNU；不实现真机 UEFI/驱动/时钟；不依赖私有输入或网络测试。
- **验收**：
  - [x] `./tools/check` 全绿；`boot/darwin/run_tests.sh`、aarch64-none-elf 交叉编译通过且无未定义符号；XNU 来源引用固定 commit+文件+行号核对。
  - [x] 映射结构用编译期断言/host 测试锁定 ABI 布局；坏输入/失败不跳转/输出不变；`boot/integrate.py` 仍能确定性打包并校验 manifest。
- **证据**：commit `925070e`；`./tools/check`（295 项主机测试全绿，新增 `tests/test_boot_darwin.py` 3 项+9 个映射 mutation、`jump.S` 机器码 ABI/旧 staging 负例检查）、`./boot/darwin/run_tests.sh`（`darwin_host: PASS`）、`./boot/e2e/run_tests.sh`（`e2e_host: PASS`）、`tests/test_boot_integrate.py` 8 项通过；aarch64-none-elf 双次构建一致（`darwin_xnu.o` sha256 `20246e43c2d010526e1c61f94f2bbbc92d172145e02aef61f961df018c8ca4ff`、`raphael_darwin.o` sha256 `5b1edb698eea95f8f9d33fdd3f6cd1262db59865167d04d89a0c278e6c567e2b`）；来源 `pins/xnu.toml` 固定 commit `d4514f0b…`，`boot_args` 1152 B/align 8，入口 x0=boot_args（`osfmk/arm64/start.s:460-472` 等）；真机内存窗口/Video/machineType 字段待取证并保持零值/调用方提供。

### T-M1-19 — 真机 boot/ABL 布局只读取证（boot v2/加载地址/AVB）

- **状态**：done（验收 commit `9f0d2d7`）
- **依赖**：T-M1-04, T-M1-PRE-01
- **目标**：在不写手机闪存的前提下，用当前 fastboot 只读状态与本机设备 boot 分区备份，核验 raphael ABL 接受的 Android boot v2 头字段/加载地址/页大小/命令行/AVB 尾部要求与 boot 分区约束；归档脱敏证据并把可作为单一事实来源的字段写入 `boards/raphael/board.toml`（附 `evidence:` 来源），供后续 `boot/pack`/`boot/integrate.py`/引导链真机胶水任务消费。
- **范围**：
  - 只读设备操作：可用 `tools/device state`/`preflight` 与 `fastboot getvar <name>`（`fastboot getvar all` 只重定向到 gitignored 临时文件，绝不接管道；不执行 `fastboot boot/flash/erase/format`、不改 GPT、不 reboot、不 `oem lock`/`fetch`）；不打印/不记录序列号、真实 MAC、私钥、完整 `getvar all` 内容到仓库或证据。
  - 只读解析本机设备备份 `备份/raphael-backup-20261225-234843/MANIFEST.sha256` 校验通过后的 `boot.img`（以及必要的 GPT/分区元数据）——仅作设备事实证据，不复制镜像/旧代码进仓、不作为构建输入；可用仓库 `boot/pack` 新增只读 inspect/解析辅助（如需要）或一次性只读脚本提取：header_version、page_size、kernel_addr/ramdisk_addr/second_addr/tags_addr/dtb_addr、kernel/ramdisk/second/recovery_dtbo/dtb size+offset、os_version、cmdline/extra_cmdline、id、AVB 尾部/`vbmeta` 结构位置与签名要求、boot 分区大小。
  - 证据归档到 `调试记录/2026-12-29-boot-layout/`（脱敏 `README.md`/`commands.txt`/`evidence.json`）；按需更新 `boards/raphael/board.toml` 新增 `[boot]`（或等价）来源化字段（加载地址/页大小/header_version/AVB 要求等）并同步 `tools/check`/测试；无法确认的事实登记待取证，不臆测。
  - 更新 `docs/STATUS.md`、`docs/SUBSYSTEMS.md`（如适用）；不改 `docs/TASKS.md`。
- **非目标**：不实现 AVB 签名/尾部生成（由后续 boot/pack 任务实现）、不生成可启动镜像、不 `fastboot boot`、不改设备状态、不提交备份镜像/私有内容/真实标识；不使用旧仓构建产物。
- **验收**：
  - [x] 证据目录完整且脱敏（无序列号/MAC/口令）；`./tools/inputs`/`./tools/check` 通过；`git diff` 无私有内容入库。
  - [x] `board.toml` 新增字段均有 `evidence:...` 或规格来源且由 `tools/check` 校验；报告列出 boot 备份 sha256、关键头字段/加载地址/AVB 结论与未测项。
- **证据**：commit `9f0d2d7`；`./tools/check`（301 项主机测试全绿，新增 `[boot]` schema 6 项负例）、`./tools/inputs`（65 entries）；脱敏证据 `调试记录/2026-12-29-boot-layout/{README.md,commands.txt,evidence.json}`；备份 `boot.img` 134,217,728 B sha256 `f68f1842b3907ec01ce95028c6026224a31dd4cf543bf47876527163c421475a` 为 Android boot v0（`page_size=4096`、`kernel_addr=0x8000`、`tags_addr=0x100`、`ramdisk_addr=0`、`dtb_addr=0`、无 AVB footer），`boot` 分区 `0x8000000` 非 A/B，独立 `vbmeta` AVB0 hash descriptor；ABL 对 v2/自定义加载地址/AVB 签名接受度留 T-M1-16。

### T-M1-20 — `boot/pack` Android boot v0/v2 支持与 `board [boot]` 事实消费

- **状态**：done（验收 commit `ebe83c4`）
- **依赖**：T-M1-09, T-M1-19
- **目标**：扩展 `boot/pack` 支持 Android boot header **v0**（实机 stock 格式，1632 B 头）与现有 **v2**（1660 B 头），消费 `boards/raphael/board.toml [boot]` 的页大小/加载地址/头版本/分区约束，提供自动识别 inspect/validate 与确定性 pack；为后续真机引导镜像布局与 RAM 启动提供可信打包器。
- **范围**：
  - `boot/pack/bootimg.py`/`pack.py`：实现 v0 header parse/validate/pack（`magic`/kernel/ramdisk/second 字段、地址、page_size、name/cmdline/extra_cmdline、v0 `id` SHA-1 公式）；保留 v2 现有功能；`inspect`/`validate` 自动识别 header_version 0/2 并报告；拒绝非法页大小/地址/越界/尺寸超出 boot 分区/v0 携带 v2-only 段等错误；确定性输出。
  - 读取 `board.toml [boot]`（页大小、header_version、加载地址、boot 分区 LBA/大小一致性等已由 T-M1-19 来源化）：CLI/库支持 `--header-version`/默认从 board 读取并对齐地址；保持 `boot/integrate.py`/现有 host 集成 v2 测试可通过（必要时显式传入 v2/现有地址，不伪称真机已验证；在 README/STATUS 标注 v0 为 stock 观测、v2 ABL 接受度待 T-M1-16）。
  - 新增/扩展测试（`tests/test_boot_pack.py` 等）：v0/v2 roundtrip、v0 id 公式、自动识别、v0/v2 地址/page/V0 无 dtb 约束、坏头/越界/超分区/错误 header_version 失败；测试必须能失败；更新 `boot/pack/README.md`、`docs/STATUS.md`、`docs/SUBSYSTEMS.md`（如适用）；不改 `docs/TASKS.md`。
- **非目标**：不实现 AVB footer/vbmeta 签名生成（后续任务）、不 `fastboot boot`/不写闪存、不改 `boot/integrate.py` 的私有输入策略/不声称 ABL 已接受 v2、不改 `boards/raphael/board.toml` 真机事实（除非发现校验缺口，单独报告）。
- **验收**：
  - [x] `./tools/check` 全绿；host 测试覆盖 v0/v2 pack/parse/validate/CLI/board 默认与失败场景；双次 pack 同输入字节一致。
  - [x] 文档列明 v0 实机事实与 v2 未验证边界；无私有内容入库。
- **证据**：commit `ebe83c4`；`./tools/check`（311 项主机测试全绿，`tests/test_boot_pack.py` 20 项、`tests/test_boot_integrate.py` 8 项）；合成 fixture 双次 pack 一致：v0 16,384 B sha256 `a7e2a16e9e515653563a9d36b74df607bee120eff4e41059715822a71210db99`（id `cd94ab06…`）、v2 20,480 B sha256 `a5bfac33c49b94150b3cec6b6a525dd5b21337ea2b4f0f6cefc6d25812ee48c7`（id `5030460b…`）；`boot/integrate.py` 显式 v2；证据 `调试记录/2026-12-29-tm1-20-boot-pack/`；ABL 对 v2 的接受度/AVB 签名仍待 T-M1-16。

### T-M1-21 — `tools/device` 受控 `ram-boot`（RAM 启动，不写闪存）

- **状态**：done（验收 commit `c5c06b4`）
- **依赖**：T-M1-04, T-M1-20
- **目标**：扩展 `tools/device` 实现只通过 `fastboot boot` 的 RAM 启动命令，为 T-M1-16 提供安全、可审计、不会误写闪存的设备启动入口（主机 mock 测试；本任务不实际启动手机）。
- **范围**：
  - 给 `tools/device` 增加 `ram-boot --image <img>`（可接受 `--root/--board` 等已有约定）：先做只读前置检查（镜像存在/可读、经 `boot/pack` v0/v2 解析与 board boot 分区大小校验、设备处于 fastboot、当前 boot/回退信息记录不覆盖），再执行 **仅** `fastboot boot <image>`（绝不调用 flash/erase/format/oem lock/fetch；不写 GPT/分区；不自动 reboot）；合并 stdout/stderr 捕获以正确识别 stderr 中的 `OKAY`（项目既有设计线索）；记录绝对路径日志（脱敏/不打印 serial），超时杀进程组并输出恢复提示（杀 fastboot、长按电源+音量下 10–15 s 重进 fastboot）。
  - 失败/中断行为明确非零退出并提示；提供 `--json` 或机器可读结果（如与现有风格一致）便于 T-M1-16 采集；不添加诊断 boot-arg/私有默认值。
  - 新增 mock tests（`tests/test_device_tool.py`）：成功（含 OKAY 在 stderr）、无设备/非 fastboot、镜像缺失/非法/超 boot 分区、超时杀进程+恢复提示、拒绝任何写命令/参数、日志绝对路径/脱敏；测试必须能失败。更新 `docs/HOST-SETUP.md`、`docs/STATUS.md`、`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md`。
- **非目标**：不执行真实 `fastboot boot`/不写设备、不实现 `flash-boot`/`erase`/overlay/`reboot`/`shot`；不改 boot/pack/board.toml 事实；不自动确认或绕过用户对持久写入的限制。
- **验收**：
  - [x] `./tools/check` 全绿；mock 测试覆盖成功/失败/超时/写命令拒绝/参数校验；`tools/device --help` 明确 RAM-only 语义。
  - [x] 文档记录 RAM 启动前置条件、日志/证据路径约定与未测项（真机 fastboot boot 留 T-M1-16）。
- **证据**：commit `c5c06b4`；`./tools/check`（325 项主机测试全绿，`tests/test_device_tool.py` 35 项，新增 14 项 ram-boot mock 测试）；`tools/device ram-boot --image` 实现镜像/board/fastboot/回退索引前置校验、仅 `fastboot boot <abs-image>` 守卫、合并 stdout/stderr 识别 stderr `OKAY`、绝对日志/脱敏、超时杀进程组+恢复提示、`--json`；未执行真机 ram-boot（留 T-M1-16）。

### T-M1-22 — M1 启动初始化序列 host 集成测试（platform/clock/CPU/UFS/USB 后端串接）

- **状态**：done（验收 commit `57cfdae`）
- **依赖**：T-M1-10, T-M1-11, T-M1-12, T-M1-13, T-M1-14
- **目标**：在不依赖真机/私有输入的 host 环境中，把已实现的 `clock-rpmh`、`platform`、`cpu`、`ufs`、`usb` 可移植模块通过同一套合成后端/状态机串起来，验证 M1 启动初始化顺序、跨模块依赖和失败传播，提前暴露模块接口/契约不一致（为后续 XNU 真机胶水提供参照）。
- **范围**：
  - 新增 host 集成 harness（如 `drivers/soc/sm8150/tests/m1_bringup_host.c` 或等价 `tests/` + `run` 脚本）：构造合成 cmd-db/RPMh/MMIO/PSCI/SPMI/UFS/USB 后端与状态记录，按合理顺序执行：clock-rpmh init → platform init（PON/RTC）→ CPU init/version/prepare CPUSS clocks → UFS init/prepare clocks/read root/mount read-only → USB init/prepare clocks/ECM init/log frame build；校验实际调用序列/参数来自 board 事实、不回退到未初始化状态。
  - 覆盖失败路径：各模块任一 backend 失败（MMIO/RPMh/SPMI/PSCI/controller/mount/PHY/clock）立即按契约传播、不泄露/不静默继续；只读根卷写入恒拒绝；USB 日志帧格式/边界与板上地址端口；clock/RPMh 资源投票/恢复等已实现行为在跨模块上下文中保持正确；测试必须能失败（mutation/negative config）。
  - 提供可重复执行入口并接入 `./tools/check`（或明确记录独立脚本），不修改各模块已验收 API/不回归现有 7 个模块测试；不改 `boards/raphael/board.toml` 真机事实；更新 `docs/STATUS.md`、`docs/SUBSYSTEMS.md`（如适用）；不改 `docs/TASKS.md`。
- **非目标**：不实现 XNU/IOKit/真实 MMIO/中断/固件加载、不接触设备、不写闪存、不声明真机 bring-up 通过、不引入私有输入/旧仓代码。
- **验收**：
  - [x] `./tools/check` 全绿（新增 host 集成测试通过且 mutation/负例能失败）；现有 `./tools/build drivers` 7/7 保持通过。
  - [x] 文档记录测试覆盖的启动序列/失败矩阵与未覆盖的真机胶水部分（留后续内核胶水/T-M1-16）。
- **证据**：commit `57cfdae`；`./tools/check`（337 项主机测试全绿，新增 `tests/test_m1_bringup.py` 12 项含 8 个模块源码 mutation）、`./drivers/soc/sm8150/tests/run_tests.sh`（`m1_bringup_host: all checks passed`）、`./tools/build drivers` 7/7 通过；覆盖 clock-rpmh→platform→CPU→UFS→USB/ECM/log UDP 5140 初始化顺序、board 参数、失败传播/回滚/只读保护；host 合成后端，不声明真机 bring-up。

### T-M1-23 — 真机引导镜像布局与 ABL→引导链入口集成

- **状态**：done（验收 commit `dae4ac0`）
- **依赖**：T-M1-09, T-M1-17, T-M1-18, T-M1-19, T-M1-20
- **目标**：把当前主机端引导集成的占位布局（v2 零加载地址、USTAR 组件 tar、分离的可重定位对象、host 占位内存图）收敛为**有来源、可校验、真机 ABL 可加载的引导镜像与入口契约**：产出确定性真机引导镜像/manifest 与 host 测试，为 T-M1-16 RAM 启动做准备；本任务不做真机 `fastboot boot`/不写闪存。
- **范围**：
  - 取证与设计（只用 pinned 规范/文档、本地既有备份只读解析与仓库内证据；不复制旧仓产物、不猜数字）：确认 ABL 可加载的 boot image header 版本/加载地址/segment 语义、arm64 入口寄存器/状态约定与交接给 stage0 的方式、ramdisk 实际格式与引导组件加载路径（或内嵌 flat image 路径）、AVB/vbmeta 在 unlocked 状态的约束（stock v0 无 footer 与自定义镜像的差异）；尽可能从既有 T-M1-19 备份解析/规范推导真机内存图与 XNU 窗口参数（`virtBase/physBase/memSize/topOfKernelData/memSizeActual`），无法离线确认的保留为显式参数并登记待取证。所有作为构建/运行时事实的数字/字段写入 `boards/raphael/board.toml` 并带 `source`（pinned 规范/文档条款/`evidence:...`）；无法确认的登记 `docs/STATUS.md`，不臆造。
  - 实现：明确并实现 ABL → `stage0` 的真实入口与载荷布局（stage0 依据真实内存图/ADT/next_entry/一次性请求构造合法 payload，串联 stage0→uefi→menu→darwin→XNU 入口），把引导链组件组织为真机可加载/可执行的镜像内容（不再依赖 host 链接或未定义加载器）；保留/更新 host E2E 测试。扩展 `boot/integrate.py`/`tools/build boot` 支持真机布局（或明确 target/profile），输出确定性镜像与 `boot-manifest.json`（真实加载地址/布局字段/哈希/校验关联）；原 v2 host 集成测试可保留或迁移但不得减弱校验；双构建字节一致，新增测试必须能失败（mutation/负例）。私有输入策略不变，产物只写 gitignored 路径。
  - 如 M1 真机入口链路必需的最小 UEFI/引导运行时后端（内存图移交、定时器/控制台/按键/块设备中的最小必需子集）在本任务实现并加 host mock 测试；不得硬编码板级地址/时序、不伪造未取证硬件；若发现 UFS/FAT 硬件驱动或显示驱动等超出范围，立即停下报告主控拆卡。
  - 文档/边界：更新 `boot/README.md`、相关组件 README、`docs/STATUS.md`、`docs/SUBSYSTEMS.md`（如适用）；不改 `docs/TASKS.md`；不改 XNU 内核/驱动（归 T-M1-24+）；不引入私有内容/旧仓代码。
- **非目标**：不执行真机 `fastboot boot`/不刷写/不改设备状态；不实现 AVB 签名生成（除非证据表明为 ABL 接受所必需且范围可控，超出停下报告）；不实现 XNU 内核胶水、platform/clock/CPU/UFS/USB 内核驱动；不实现显示面板/触控/菜单 UI；不写闪存。
- **验收**：
  - [x] `./tools/check` 全绿（348 项）；`./boot/stage0/run_tests.sh`、`./boot/uefi/run_tests.sh`、`./boot/darwin/run_tests.sh`、`./boot/e2e/run_tests.sh`（如涉及）通过；新增测试覆盖真机布局/入口字段/内存布局/失败路径/确定性并能抓到缺陷（mutation 必须失败）。
  - [x] `boards/raphael/board.toml` 新增/修改事实均有来源且由 `tools/check` 校验；真机镜像双次构建字节一致、manifest 校验通过；无私有/敏感内容入库；未测真机行为明确登记到 `docs/STATUS.md` 并留 T-M1-16。
- **证据**：验收 commit `dae4ac0`；`./tools/check` 348 项全绿；`./boot/device/run_tests.sh`（`device_host: all checks passed`）、`./boot/e2e/run_tests.sh`（`e2e_host: PASS`）、boot/menu、boot/stage0（+build）、boot/uefi（+build）、boot/darwin（+build）通过；`tests/test_boot_device.py` 10 项（含 4 个 `device_plan.c` mutation、manifest 篡改/非规范 gzip/失败路径、双构建一致与 AArch64 ELF 无未定义符号）；真实仓库配置设备链 `raphael_device_chain.bin` 14,616 B sha256 `7395bc05a10654da670fc8a7a5230f7f4bafd9f5b7acbbb1f27f566a0301cad7`、`raphael_device_chain.json` sha256 `2835f7165c23799e369d7eeef10bb639dc3cd6c8eab55b86fe58aea28443118d`、ELF sha256 `4e04e97c42b2d7e4f1429343115768ed43f647768dc9a19fba565e3e075df64d`；`raphael_stage0.bin` 不变 sha256 `28235d658abe7b64cbbc75cf19ce69ad36ddc4113091f6f6dcd8c3586e5a3d32`；证据 `调试记录/2026-12-29-tm1-23-boot-layout/{README.md,commands.txt,evidence.json}`；未测真机 ABL 加载基址/入口状态/AVB/vbmeta 与 XNU 窗口真机值（归 T-M1-16）。

### T-M1-24 — XNU 内核启动适配与 `platform`/`clock`/`cpu` 真机后端胶水

- **状态**：done（验收 commit `f68e6b5`；kernel CI run `52438770108` 成功）
- **依赖**：T-M1-10, T-M1-11, T-M1-12, T-M1-18, T-M1-23
- **目标**：在 pinned `xnu-11215.81.4` + `tools/xnu-tree` 上实现最小 XNU 启动适配与 `platform`/`clock-rpmh`/`cpu` 真机后端胶水，使内核能在 macOS CI 编译链接并具备 host 可测的 MMIO/SPMI/RPMh/SMC 后端，为 T-M1-16 真机 bring-up 提供内核侧基础；不接触设备。
- **范围**：
  - 树内最小补丁（经 `tools/xnu-tree` 开发/导出/verify，每补丁带来源/许可/说明，禁止旧式 stage 脚本/fuzz/手工行号补丁）：按 pinned XNU 源码证据实现最小启动适配（消费 DarwinLoader 传入的 `boot_args`、入口/内存窗口/ADT 交接所需的最小适配、外部模块 bring-up 调用入口/链接 hook）；一切改动遵循最小机制与单一路径，不引入旧仓补丁/代码、不新增未登记 boot-arg。
  - 内核胶水模块/源（遵守模块目录、`module.json`、命名与所有权规则）：为 `platform` 提供真机 MMIO/SPMI PMIC arbiter 传输与 trigger 回调；为 `clock-rpmh` 提供 GCC MMIO 与 RPMh RSC/TCS/cmd-db 访问后端；为 `cpu` 提供 SMC conduit 调用与 platform trigger 绑定；实现最小 bring-up 初始化顺序（可参照 T-M1-22 host 序列），错误传播不吞、无无来源重试/魔法延迟；所有寄存器/地址/时序来自 `board.toml`/pinned 来源；未确认硬件后端不臆造，登记待取证。
  - 内核日志输出：提供/预留可测试的最小日志 sink/ring 接口供后续 USB/ECM 胶水接入（T-M1-26）；不新增未登记 boot-arg/诊断开关。
  - 验证与文档：`./tools/check`、`./tools/build drivers`、`./tools/xnu-tree verify`（按仓库入口）、kernel CI macOS 构建链接通过且 `kernel-manifest.json` 含新补丁/模块 marker；新增可移植逻辑 host tests 与 mutation 必须能失败；更新 `docs/STATUS.md`、`docs/SUBSYSTEMS.md`、对应子系统 manifest（`core-kernel`/`platform`/`cpu`）与模块 README；不改 `docs/TASKS.md`。
- **非目标**：不实现 UFS/HFS+ 胶水（T-M1-25）与 USB/ECM/UDP 日志胶水（T-M1-26）；不做真机 RAM 启动/写设备；不实现完整 cpufreq/DVFS/充电/显示/GPU；不改已验收可移植模块的 API/行为（如确需修改先停下报告主控）。
- **验收**：
  - [x] `./tools/xnu-tree verify` 可复现（2 patches，tree `1e19207e3980c9b40dbad57fcd3ff3128e7467fe`）；`./tools/check` 361 项全绿；`./tools/build drivers` 9 模块 12/12 通过；新增 host/mutation 测试能失败（`tests/test_kernel_boot_glue.py` 13 项含 16 个 C host test mutation）；本地 arm64e `-mkernel` 6 个新对象编译/符号/marker/`smc #0` 核对通过。
  - [x] kernel CI 成功且 `kernel-manifest.json` 含新增补丁/模块 marker（历史 billing 阻塞已于仓库改公开后解除；workflow_dispatch run `52438770108` on commit `6c53623` 成功：`kernel.macho` 13,535,520 B sha256 `9083dda596c3816fa3367e90fb0da5616971f4a3392e733dbe5a3345cdf8aaab`、`kernel-manifest.json` 校验 OK，`modules_built/modules_linked=true`，9 个模块 marker 全部命中（含 `kernel-log`/`bringup`），`patch_tree_sha256=daab1b6b…`，runner `macos-15-intel`/Xcode 16.2/macOS 15.3 RELEASE ARM64 VMAPPLE）。
  - [x] 每处寄存器/常量/钩子有 pinned XNU/Linux 行号或 `board.toml` 来源；明确列出未测/待取证项（真机 SMC/SPMI/RPMh/RTC/8 核证据归 T-M1-16）；无私有内容入库。
- **证据**：实现 commit `f68e6b5`、文档/阻塞记录 commit `e0c5a9f`；kernel CI run `52438770108`（artifact `kernel-macho`：`kernel.macho` sha256 `9083dda5…`、`kernel-manifest.json` sha256 `c4bd3c3f…`）；XNU 补丁 `core/0001-adapt-darwinloader-boot-args-and-call-external-bringup.patch`（sha256 `52302b0c…`）；新模块 `drivers/board/raphael/bringup`、`drivers/common/kernel-log` 及 platform/clock-rpmh/cpu 真机后端源；本地验证证据 `调试记录/2026-12-29-tm1-24-kernel-boot-glue/{README.md,commands.txt,evidence.json}`。

### T-M1-25 — XNU UFS/HFS+ 只读根卷内核胶水

- **状态**：done（验收 commit `e6273b4`；kernel CI run `52456949721` 成功）
- **依赖**：T-M1-13, T-M1-24
- **目标**：为可移植 `soc/sm8150/ufs` 核心提供真机 UFSHCI/QMP PHY 与 XNU HFS+ VFS 只读根卷挂载胶水，能经 kernel CI 编译链接并在 host 合成后端测试，保持无条件只读，为 T-M1-16 真机只读挂载做准备。
- **范围**：
  - 按 pinned mainline UFS/QMP/XNU HFS+ 源码证据（登记路径/行号/pin，不复制 XNU 源码进仓，不改写自定义文件系统解析器）实现/补齐 UFS 控制器最小初始化（UFSHCI 寄存器、QMP PHY 序列、reset/时钟/电源轨中已取证部分、DMA/描述符只读块读取等，全部有来源；未取证项不臆造，可注入后端并登记待取证）；把 `mount_hfsplus_root` 回调绑定到 XNU 现有 HFS+ 实现完成只读根挂载；写路径继续无条件拒绝。
  - 内核胶水归属 `drivers/soc/sm8150/ufs`（按现有模块结构增加内核胶水源/backend，遵守 `module.json` 契约与 `board.toml` 几何/窗口来源）；任何新硬件数字写入 `board.toml` 带来源；如需新增 pinned 路径更新 `pins/linux-reference.toml` 并校验（raw HTTP 200 核验）；如涉及树内补丁经 `tools/xnu-tree` 管理。
  - host 合成寄存器/DMA/mount 后端测试覆盖初始化顺序、越界/对齐/错误传播、写锁、只读挂载失败路径与 mutation（必须能失败）；kernel CI 成功且 manifest 含新 marker；更新 `docs/STATUS.md`、`docs/SUBSYSTEMS.md`、`kernel/subsystems/storage/manifest.toml`、模块 README；不改 `docs/TASKS.md`。
- **非目标**：不实现写/flush/durability/journal、不构建完整 rootfs（M2）、不碰 `userdata` 以外分区、不做真机验证/写设备；不改变 XNU HFS+ 语义（除最小绑定必要补丁）；不改已验收可移植核心 API/行为（确需修改先报告主控）。
- **验收**：
  - [x] `./tools/check` 全绿（375 项）、`./tools/build drivers` 9 模块 14/14 通过、`tools/xnu-tree verify` 可复现（4 patches，tree `ca6fe0b54d0aa0b526746df7ddc96b93655b231b`）、kernel CI run `52456949721` 成功（`kernel.macho` 13,970,968 B sha256 `d9cd73b829a4e3b368b835dd16b77bb9ca5168cd1346b62cf4613dfb16604352`，`kernel-manifest.json` validate OK，9 模块 marker 全部命中，`patch_tree_sha256=9cc57d8a4b6119986590f7edebda9e7e087d7b169fea3289fbc091ec273cde4d`）；host mock/mutation 测试能失败（`tests/test_storage_glue.py` 10 项含 10 个 C mutation + setup hook 负例）。
  - [x] 来源引用完整、无私有内容；真机只读挂载证据登记归 T-M1-16。
- **证据**：实现 commit `e6273b4`（HEAD 回填 `9709bea`）；kernel CI run `52456949721`（`kernel-manifest.json` sha256 `65c99a0e1eb9ccc8549084f46067d2b47220202026fff3c4a21f34f8efc5e75c`）；XNU 补丁 `core/0002-add-built-in-apple-oss-hfs-filesystem.patch` sha256 `693d7f65503ebae266947c6489d6a8c385f0f3317307bb2652bd8e9881e6f2bb`、`core/0003-bind-read-only-ufs-root-to-hfs-mount.patch` sha256 `2e42eb7bb7942dbc3c10c0abc9db0487aa272176c6f3c226be038fe1575cfbb1`、setup hook `kernel/setup/10-stage-hfs-source.py` sha256 `0278ce7b6fda829e46b59c1c53efde54d779feccde9b9c8722de584efa758f01`；证据 `调试记录/2026-12-29-tm1-25-ufs-hfs-glue/{README.md,commands.txt,evidence.json}`；未测真机 UFSHCI/QMP PHY/clock/HFS+ 挂载证据（归 T-M1-16）。

### T-M1-26 — XNU USB DWC3/CDC-ECM 胶水与 UDP 5140 内核日志

- **状态**：done（验收 commit `cb8d22f`；kernel CI run `52469188788` 成功）
- **依赖**：T-M1-14, T-M1-24
- **目标**：为 `soc/sm8150/usb` 可移植核心提供 raphael 真机 HS PHY/DWC3 事件与 TRB/EP0 控制传输及 IOKit/DMA 胶水，打通 USB CDC-ECM 枚举与内核日志 UDP 5140 输出，为 T-M1-16 提供观测通道。
- **范围**：
  - 按 pinned mainline DWC3/PHY/CDC-ECM 证据实现：HS PHY 初始化（含 `board.toml [usb]` 的 `param-override-seq` 等已取证事实，逐项来源）、DWC3 事件缓冲/事件处理、TRB/端点传输与 EP0 控制传输（设备/配置/字符串/CDC class 请求）、CDC-ECM 数据收发与最小网络路径（M1 不要求 DHCP；内核日志 UDP 5140 按已有地址/端口事实）、XNU IOKit/中断/DMA 胶水与运行时 MAC 注入（私有 lock 运行时读取，绝不入库/不打印敏感值）；所有寄存器/时序有来源，不写无来源重试/延迟。
  - 内核日志 sink：把 XNU/驱动启动里程碑日志经已验收 `sm8150_usb_log_*` 帧路径发送到主机 `192.168.7.1:5140`；不新增未登记 boot-arg/诊断开关。
  - host 合成 MMIO/DMA/PHY/事件/主机交互测试覆盖枚举/EP0/TRB/ECM/日志帧/失败路径与 mutation（必须能失败）；kernel CI 编译链接成功且 manifest 含新 marker；更新 `docs/STATUS.md`、`docs/SUBSYSTEMS.md`、`kernel/subsystems/usb/manifest.toml`、模块 README；不改 `docs/TASKS.md`。
- **非目标**：不实现 SSH server（T-M1-15 延后 M2）、不做 USB host/mass storage/USB3/QMP PHY、不做 Wi-Fi/蓝牙、不做真机枚举/写设备（T-M1-16）；不改已验收可移植核心 API/行为（确需修改先报告主控）。
- **验收**：
  - [x] `./tools/check` 388 项全绿、`./tools/build drivers` 9 模块 17/17 通过、`tools/xnu-tree verify` 5 patches（tree `b98cfe73353544b37c51b699b2b70fa274d2af73`）、kernel CI run `52469188788` 成功（`kernel.macho` 14,004,728 B sha256 `8fc928b0b295a7f24fb0f298fdd0882924b859c90092bfdb56cac89183563e1a`，`kernel-manifest.json` validate OK，9 模块 marker 全部命中含 `sm8150_usb`，`patch_tree_sha256=08d7dda15aa16b6e595cecbb0ae2a1dd1cf9271794c9ed98f6c2e3e60312b9f1`）；host mock/mutation 测试能失败（`tests/test_usb_glue.py` 及 3 个新 C host test）。
  - [x] 来源引用完整、无私有 MAC/序列号/密钥入库（真实 lock 未改、值不打印；测试用合成 MAC）；真机 USB 枚举/UDP 5140 日志证据登记归 T-M1-16。
- **证据**：实现 commit `cb8d22f`（HEAD 回填 `f2e99c3`）；kernel CI run `52469188788`（`kernel-manifest.json` sha256 `acb05b0abc3f76e82eccf498a0c4faaf34a5975f737731559645d669160f4a04`）；XNU 补丁 `core/0004-start-usb-glue-after-root-mount.patch`；证据 `调试记录/2026-12-29-tm1-26-usb-ecm-glue/{README.md,commands.txt,evidence.json}`；未测真机枚举/UDP 5140、PHY 供电轨/Type-C/extcon/GIC SPI 133 中断、`usb_peer_mac`（归 T-M1-16）。

---

### T-M1-27 — 引导链 XNU 镜像布局修复（Mach-O 段加载/flatten + boot_args/ADT 可映射重排）

- **状态**：done（验收 commit `50d3c17`；`./tools/check` 702 项全绿、`./boot/device/run_tests.sh` 及各 boot 测试通过、`tools/xnu-tree verify` 7 patches 未回归；真实 kernel artifact flatten 14,090,240 B sha256 `f57f6ea4…`，新 device daily 镜像 5,017,600 B sha256 `01deca76…` 双构建字节一致、`boot/pack validate`/manifest 校验通过；源码级映射：ADT `0x80dfd000`、`boot_args` `0x80e2b000` ≥ `kernel_base`/end_kern 映射内）
- **依赖**：T-M1-23, T-M1-16 阻塞取证
- **目标**：修复 `boot/device`/`boot/integrate.py` 的两项必现启动阻塞，使 device 目标镜像能把 XNU 的 Mach-O 段正确加载到链接地址对应位置，并让 `boot_args`/ADT 落在 XNU bootstrap KVA 映射可访问的物理区间；不接触设备、不执行 `fastboot boot`。
- **范围**：
  - 按 pinned XNU `osfmk/arm64/start.s`（bootstrap KVA 映射从 kernel Mach-O header 物理地址起向上）/`arm_init.c`/`pexpert/arm/pe_init.c` 证据，修复 `boot/device/layout.py`、`boot/device/build.py`、`boot/device/src/device_plan.c`、`boot/device/arch/aarch64/*` 与 `boot/integrate.py`：
    1) 实现 kernel Mach-O 段加载或构建期确定性 VM-offset flatten（解析 `LC_SEGMENT_64` 的 vmaddr/fileoff/filesize/vmsize、BSS 零填充、段权限/边界/重叠/越界校验、入口 LC_UNIXTHREAD/LC_MAIN 解析），保留原始 kernel artifact hash 关联并在 manifest 记录 flattened image hash/布局；禁止把 raw `kernel.macho` 直接平铺。
    2) 重排 device image/kernel/boot_args/ADT 的物理布局与静态存储（`device_stage1_storage`/boot_args 等），确保 `boot_args` 与 ADT 物理地址 ≥ kernel_base 且落在 XNU bootstrap 映射范围/`topOfKernelData` 语义内（明确按 XNU 证据计算 `deviceTreeP` KVA、`memSize`/`topOfKernelData` 与 memory-map regions），不再依赖“kernel 之前”的未映射区。
    3) 更新 manifest schema/校验（hash/布局/段）/`boot/device/README.md`/`boot/README.md`/STATUS 相关说明与受影响测试；保留显式窗口参数注入契约，不臆造默认真机窗口值；不新增未登记 boot-arg/诊断开关/重试启发式。
  - 增加 host 合成 Mach-O fixture 测试与 mutation（重排顺序、段偏移/越界/重叠/BSS 缺失/入口错误/flatten 未执行/映射范围错误/失败仍跳转必须被拒）；使用本机真实 kernel artifact（如 `artifacts/kernel-ci/run-52623255807/kernel.macho`）做构建校验 smoke，产物只写 gitignored 目录；更新 `boot/device/run_tests.sh`、`tests/test_boot_device.py`、`tests/test_boot_integrate.py` 等，确保 `./tools/check` 全绿、`./boot/device/build.sh`/`./boot/e2e/run_tests.sh` 通过、`tools/xnu-tree verify` 不回归。
  - 证据归档工作区 `调试记录/2026-12-30-tm1-27-boot-layout/`（脱敏 README/commands/evidence.json：真实 kernel flatten/布局摘要、双构建确定性、测试/mutation 结果）；不提交私有/大产物；不改 `docs/TASKS.md`。
- **非目标**：不接触设备/不执行 `fastboot boot`/不写手机；不做早期日志出口（若修复后仍无日志另拆任务）；不改 XNU 源码/补丁（除非需最小适配且先报告主控）；不实现驱动功能；不改已验收模块 API/安全策略。
- **验收**：
  - `./tools/check` 全绿；`./boot/device/run_tests.sh` 与相关 boot 测试通过；真实 kernel artifact 可经 flatten 生成合法 device 镜像并通过 `boot/pack validate`/manifest 校验（双次构建字节一致）；源码级验证 `boot_args`/ADT 在映射区间、kernel 段按 VM 偏移/flatten 正确；新增 mutation 能捕获原阻塞（旧 raw copy/旧布局必须失败）。
- **证据**：commit `50d3c17`；`./tools/check` 702 项全绿；`./boot/device/run_tests.sh`/boot 各测试通过；`tools/xnu-tree verify` 7 patches tree `130a987c…`；真实 kernel artifact `run-52623255807/kernel.macho` 14,006,248 B sha256 `7125251e…` → flattened 14,090,240 B sha256 `f57f6ea4…`（`__TEXT` vmaddr `0xfffffe0007004000`、LC_UNIXTHREAD pc `0xfffffe000727a488`/entry offset `0x276488`、`__DATA` BSS 802,816 B 零填充、`__BOOTDATA/__LINKINFO/__LINKEDIT` 按 VM 偏移重排、`__CTF` 校验不映射）；新 device daily 镜像 `artifacts/m1-ram-smoke-bootfix/boot-daily/boot-raphael-daily-device-0.1.0.img` 5,017,600 B sha256 `01deca76…`、manifest sha256 `a816e4e2…`，显式参数 `image-base 0x80080000`/`xnu-virt-base 0xfffffe0006f77000`/`xnu-top-of-kernel-data 0x80e2d000`/`xnu-entry-offset 0x276488`；源码级映射验证 ADT `0x80dfd000`→KVA `0xfffffe0007d74000`（end_kern）、`boot_args` `0x80e2b000`→KVA `0xfffffe0007da2000`、handoff 末端 `0x80e2d000` = top_of_kernel_data；新增 `boot/device/macho.py`、layout/device_plan/header/integrate 改动、10 个 device_plan.c mutation、manifest/flatten/旧 raw/旧参数负例；证据 `调试记录/2026-12-30-tm1-27-boot-layout/`；未测/遗留：未接触设备/未 boot，真机 ABL/入口/日志/8 核/RTC/UFS/HFS+ 与 recovery 验证仍归 T-M1-16；早期日志出口与 host USB ECM 网络配置待重试前确认；`xnu_owned_size` 仍暂定基线。

---

### T-M1-28 — ABL boot handoff 兼容修复（appended FDT 单变量 + 证据化镜像布局）

- **状态**：done（验收 commit `c5f0efb`；`./tools/check` 707 项全绿、boot 全部测试通过、`tools/xnu-tree verify` 7 patches、`tools/inputs` OK；真实 kernel artifact 重建镜像 `artifacts/m1-ram-fdt/boot-daily/boot-raphael-daily-device-0.1.0.img` 5,517,312 B sha256 `68b34ab6…`、manifest sha256 `c931fc32…`；已单变量仅追加 FDT `500,282 B` sha256 `53b0a70f…`，offset 5,008,781；ABL 真机接受度待 T-M1-16）
- **依赖**：T-M1-16 retry-1, T-M1-27（`50d3c17`）
- **目标**：按只读取证的 stock/已验证镜像布局差异，修复 device 目标 Android boot v0 镜像的 ABL handoff 兼容性（首要单变量：在 kernel 段 gzip stream 后追加合法 FDT `d00dfeed`），保持其余变量不变，host 可构建/校验，再由 T-M1-16 单次 RAM 重试验证。
- **范围**：
  - 只读解析 stock 备份 `boot.img`（以及工作区既有已验证镜像仅作格式线索，不作为新构建输入/不复制旧仓代码/产物）确认 appended FDT 的位置/长度/头字段/与 gzip stream + kernel_size/page 对齐关系；明确 FDT 来源（如本地私有设备备份提取并登记私有输入/哈希/锁规则，或生成最小 FDT；若使用私有 FDT 不得入库/打印内容，必须 record lock/来源，不靠旧仓产物；如不能合规生成/提供来源先报告主控）。
  - 在 `boot/device`/`boot/integrate.py`/必要时 `boot/pack` 增加 device 目标 appended FDT 支持（保持 host target 不回归；manifest 记录 FDT 来源/hash/size/offset 与 kernel section 校验；`boot/pack validate`/`validate_boot_manifest` 校验 FDT 魔数/长度/边界/哈希、拒绝截断/篡改/重复 FDT；不改变非必要的 header 字段，保留显式参数契约）。
  - 明确记录单变量实验计划：本轮仅加 appended FDT（`ramdisk_addr=0`/其余同 retry-1）；若 T-M1-16 重试仍无 ABL handoff，下一步再评估 `ramdisk_addr=0x800000`/合法 ramdisk 段、加载地址；不在本任务执行 `fastboot boot`/不接触设备/不写闪存；不引入未来源数字/魔法延迟/诊断 boot-arg。
  - host tests + mutation（FDT 缺失/坏魔数/长度越界/尾部截断/顺序/哈希/manifest 篡改/无 FDT 的旧镜像必须失败）；真实 kernel artifact 重建 device daily 镜像双构建字节一致并通过 `boot/pack validate`/manifest 校验（产物只写 gitignored，例如 `artifacts/m1-ram-fdt/`）；证据归档工作区 `调试记录/2026-12-30-tm1-28-abl-handoff/`（脱敏摘要，不泄露 FDT/私有值）。
  - 更新 `boot/device/README.md`/`boot/README.md`/`boot/pack/README.md`、必要时 `boards/raphael/board.toml`/pins（如 FDT 来源事实需披露则必须带来源且无私有内容）、`docs/STATUS.md`/`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md`；确保 `./tools/check`、boot 全部测试、`tools/xnu-tree verify` 不回归。
- **非目标**：不执行真机 `fastboot boot`/不写闪存（T-M1-16）；不做早期日志、ECM 主机 MAC 对齐或其它变量（留后续单独任务）；不改 XNU 补丁/驱动；不弱化校验/安全策略；若需来源不合规 FDT，停下报告主控。
- **验收**：
  - `./tools/check` 全绿；boot/device 测试与新增 mutation 通过；stock/旧格式只读证据清楚；真实 kernel device 镜像可复现构建、manifest/`boot/pack validate` 通过且包含合法 appended FDT；不改设备状态。
- **证据**：commit `c5f0efb`；`./tools/check` 707 项全绿；boot 全部测试通过；`tools/xnu-tree verify` 7 patches tree `130a987c…`；`./tools/inputs` 65 entries；stock `boot.img` MANIFEST 52/52 只读解析：kernel 段 gzip 流 18,189,850 B 后跟 4 个完整 FDT（总 1,995,964 B），`dtbo.img` 20/20 FDT overlay 合法；新 `boot/pack validate` 拒绝旧无 FDT 镜像；真实 kernel artifact 重建 device daily 镜像 5,517,312 B sha256 `68b34ab69ad7cfc1b2be7a2a6d8c183d8cb2447048b598df49724c42cb2493f4`、manifest 21,985 B sha256 `c931fc32343f044f4cdf156a01109ef3664141e1b63881d1b0b2ae4ba2378c02`，`validate_boot_manifest` errors=[]、双构建字节一致；单变量差异仅 `kernel_size` 5,008,781→5,509,063 与 id（FDT source=stock 备份显式 `--fdt`，仅运行时提取到 gitignored artifacts，未入库；sha256 `53b0a70ff3b8dcaa8160ed17b21f50b393d01189a9acaaf7ca6a9c7e03f682dd` / 500,282 B）；新增 `boot/pack` gzip+FDT 解析/校验、`boot/integrate.py` FDT 参数/manifest 字段、mutation/负例测试；证据 `调试记录/2026-12-30-tm1-28-abl-handoff/`；未测/遗留：ABL 真机是否接受 appended FDT 及后续 XNU/日志/8 核/RTC/UFS/HFS+/recovery 验证留 T-M1-16 单次重试；若仍无 handoff 下一变量为 `ramdisk_addr=0x800000`/合法 ramdisk 段，之后才评估加载基址；未改早期日志/ECM MAC 对齐/XNU 补丁/驱动。

---

### T-M1-29 — RAPHAEL-specific FDT 生成/叠加与镜像构建（FDT 兼容性单变量）

- **状态**：done（验收 commit `b77ecb5`；`./tools/check` 715 项全绿、boot 全部测试通过、`tools/xnu-tree verify` 7 patches、`tools/inputs` OK；RAPHAEL FDT 717,892 B sha256 `12e9f21d…`（board-id `0x28 0x0`/msm-id `0x153 0x20000`、4,042 节点/21,516 props），device daily 镜像 5,738,496 B sha256 `5d35857e…`/manifest sha256 `1dd5d571…`，双构建字节一致、`boot/pack validate`/manifest errors=[]；仅 FDT 内容/长度及联动 kernel_size/id/页对齐变化；ABL 真机接受度待 T-M1-16 retry-3）
- **依赖**：T-M1-16 retry-2, T-M1-28（`c5f0efb`）
- **目标**：解决 retry-2 的 ABL `Load Error` 中 FDT 兼容性变量：基于只读取证的 stock `boot.img` base FDT + `dtbo.img` overlay（RAPHAEL/board-id `0x28` #15）与旧验证镜像仅作格式线索，生成/校验 RAPHAEL-specific FDT（或实现/验证正确的 base+overlay/序列规则），以**只改 FDT 变量**的镜像重建供 T-M1-16 单次重试；不接触设备/不执行 fastboot。
- **范围**：
  - 只读取证 `../备份/raphael-backup-20261225-234843/{boot.img,dtbo.img}`（MANIFEST 校验；不复制进仓库、不打印 FDT 私有内容）：确认 stock boot 4 个 base FDT 与 dtbo 20 个 overlay 的 id/board-id/msm-id/配置；按 Qualcomm dtbo overlay 规则/公开规范（固定来源 pin，例如 dtc/libfdt/公开 dtbo 格式文档；若需新工具/库 pin，记录来源/许可/哈希并核验）将 dtbo #15（RAPHAEL/board-id 0x28）应用到匹配 base FDT 或确定 stock/旧验证镜像实际使用的 FDT 形态（单 FDT/多 FDT 序列/overlay 的应用时机），用旧验证镜像 FDT 作为格式线索只读比对（不作为新构建输入/不复制旧仓代码/产物）；输出 RAPHAEL-specific FDT 到 gitignored artifacts（显式路径，来源/哈希记录在 manifest，私有字节不入库）。
  - 在 `boot/device`/`boot/integrate.py`/broad `boot/pack` 中补足所需的 FDT 生成/叠加/选择工具/封装与契约（可复用 T-M1-28 显式 `--fdt` 输入或新增 `--stock-boot/--dtbo/--dtbo-index` 等显式私有输入参数，必须保持 host target 不回归、缺输入/坏 FDT/private tracked path 失败、不引入来源不明 FDT/预编译、不改其它 boot header 变量；若生成 FDT 需要来源 pin/许可，写入 pins/README）。
  - 用真实 kernel artifact（`artifacts/kernel-ci/run-52623255807/kernel.macho`）+ RAPHAEL-specific FDT 重建 device daily 镜像（其余参数/FDT offset 规则/`ramdisk_addr=0` 等与 retry-2 完全一致，只改 FDT 内容；双构建字节一致、`boot/pack validate`/`validate_boot_manifest` errors=[]）；记录 FDT board-id/msm-id/长度/hash（公开可披露的结构摘要，不泄露私有字节）与镜像/manifest 哈希；产物只写 gitignored（如 `artifacts/m1-ram-fdt-raphael/`）。
  - host tests + mutation：覆盖 FDT overlay 应用正确性（错误 base/错误 board-id/缺 overlay/重复/坏 header/越界/坏 checksum/无 RAPHAEL overlay 必须失败）、显式输入校验、manifest 校验、旧 FDT/旧镜像失败；真实构建 smoke（若私有备份存在）；证据归档工作区 `调试记录/2026-12-30-tm1-29-fdt/`（脱敏摘要）。
  - 更新 `boot/device/README.md`、`boot/README.md`、`pins/*.toml`（如需）、`docs/STATUS.md`、`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md`；确保 `./tools/check` 全绿、boot 全部测试、`tools/xnu-tree verify` 不回归；不弱化检查/安全策略。
- **非目标**：不接触手机/不 `fastboot boot`/不写闪存（T-M1-16 重试）；不改 `ramdisk_addr`/ramdisk/加载基址（留后续单独变量）；不做早期日志/ECM MAC；不改 XNU 补丁/驱动；不提交私有 FDT/输入/旧仓产物/大产物；若 overlay/FDT 规则需大范围新工具或用户决策，立即停下报告主控拆分。
- **验收**：
  - `./tools/check` 全绿；boot 测试与新增 mutation 通过；只读取证清楚、FDT 来源/规则有依据；真实 kernel 重建单变量镜像通过校验且 manifest 记录 FDT 摘要/哈希与原始输入来源；无私有内容入库。
- **证据**：commit `b77ecb5`；`./tools/check` 715 项全绿；`tests/test_boot_device.py` 等 68 项通过；boot 各 run_tests 通过；`tools/xnu-tree verify` 7 patches tree `130a987c…`；FDT 717,892 B sha256 `12e9f21d870bc83b5ba228001657ec818752e1f3b2eb05620d8885b7e52959af`（`d00dfeed`/v17/last_comp 16；identity `RAPHAEL`/board-id `0x28 0x0`/msm-id `0x153 0x20000`/compatible 三串；4,042 节点/21,516 属性/1,826 phandle/3,346 base 节点保留/无 overlay plumbing）；FDT offset 5,008,781、kernel section 5,726,673 B sha256 `3293268d…`；镜像 `artifacts/m1-ram-fdt-raphael/boot-daily/boot-raphael-daily-device-0.1.0.img` 5,738,496 B sha256 `5d35857e7e3da922d27dce11353bb4e8e0441e6d322b27850add4bbd0725c3e2`、manifest 24,374 B sha256 `1dd5d571…`；单变量对比 flat/gzip/ADT/chain/layout/cmdline/bootargs/地址（`ramdisk_addr=0`）与 retry-2 完全一致；新增 `boot/device/fdt.py`（overlay 语义来源 AOSP libufdt `android-11.0.0_r1 bc3fce02…`、pinned Linux `fdt_overlay.c`、Devicetree Spec v0.4；本地 dtc/fdtoverlay 1.7.0-2build1 仅对照）、`boot/integrate.py`/`tools/build`/`board.toml [boot]`/pins/tests；证据 `调试记录/2026-12-30-tm1-29-fdt/`；未测/遗留：未接触设备/未 fastboot；ABL 真机接受度与 XNU/日志/8 核/RTC/UFS/HFS+/recovery 验证归 T-M1-16 retry-3；若仍 Load Error 下一变量按预注册为 `ramdisk_addr=0x800000`/合法 ramdisk 段；未改 XNU 补丁/驱动。

---

### T-M1-30 — Post-handoff 早期可观测性：root mount 前 USB 内核日志通道/阶段诊断

- **状态**：done（验收 commit `167ed8a` + 回填 `189bf07`；`./tools/check` 724 项全绿、`./tools/build drivers` 12 模块 23/23；`tools/xnu-tree verify` 7 patches tree `9ffd8148…`；kernel CI run `52752763643` 成功，`kernel.macho` 14,022,664 B sha256 `66af6f55…`、manifest validate OK、12 marker 全命中、7 patches `2bf2c38b…`；核心：`core/0004-start-usb-glue-before-root-mount.patch` 将 USB/log sink 提前到 `bsd_init()` `net_init_run()` 后、`inittodr()`/root mount 前，`raphael_kernel_usb_stage()` 保留 ring/失败不阻止 root mount，无新 boot-arg；真机早期日志证据留 T-M1-16 retry-4）
- **依赖**：T-M1-16 retry-3 阻塞取证, T-M1-24（kernel-log/ring）, T-M1-26（USB glue）, T-M1-27/29（布局/FDT）
- **目标**：在 XNU 安全可达的最早阶段启动 USB DWC3/CDC-ECM + kernel-log UDP 5140 sink（目标：`bsd_init` 中 root mount 前），使 `raphael_kernel_bringup` 的 ring 日志及 root mount 前/期间日志能够输出到主机，定位 retry-3 的 post-handoff 复位点；不接触设备、不执行 `fastboot boot`。
- **范围**：
  - 读 pinned XNU `bsd/kern/bsd_init.c`（当前 patch `core/0004` 在 mountroot 后调用 `raphael_kernel_usb_start`）与 IOKit/thread/DMA 证据（`osfmk/kern/kern_start.c`/IOKit 初始化次序、`IOCreateThread`/`IOMallocContiguous`/`ml_io_map`/`SecureDT` 可用点），确定最早安全位置（候选：`bsd_init` 完成 `bsd_bufferinit`/`IOKitInitializeTime`/`vfsinit` 后、调用 `raphael_kernel_mount_root`/`vfs_mountroot` 之前；或证明必须更早/更晚并说明依据）。
  - 实现 root mount 前日志通道：调整 `kernel/patches/.../core/0004-*.patch`（遵循“改原补丁而非叠新补丁”，经 `tools/xnu-tree` 提交/导出/verify，保持 `.license`/series 干净）或必要的 USB glue 最小改动（不改已验收可移植 API/行为，若必须改动先说明；保持单一路径，不保留重复启动/无需要的开关；不新增 boot-arg/诊断开关），在安全点启动 USB glue 并 flush `kernel-log` ring（包含 bringup/boot_args/clock/platform/cpu 等既有日志），确保 USB 启动/输出失败不阻止 XNU 继续 root mount，且不影响已验收的 USB/UDP 行为；host 测试/mutation 覆盖调用位置/失败不吞/重复调用/幂等/无新开关；构建/本地对象/符号/marker 检查；`tools/xnu-tree verify` 可复现。
  - 若 root mount 前 `IOCreateThread`/DMA/IOKit 尚不可用，给出源码证据并实现替代的最小轮询/同步发送路径（复用既有 `sm8150_usb_xfer`/`sm8150_usb_glue` 可移植逻辑，不臆造硬件序列/延迟），或明确报告该路径阻塞点并提交最小安全诊断方案（如 boot chain stage 可观测方式）供主控决策，不伪造可运行。
  - 确保 kernel CI 成功、manifest validate OK、12 模块 marker 保持、无私有内容入库；更新 `kernel/subsystems/{core-kernel,usb}.manifest`/模块 README/`pins/xnu.toml` 引用（如需行号更新）、`docs/STATUS.md`/`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md`。
- **非目标**：不接触设备/不 `fastboot boot`/不写闪存（验证仍由 T-M1-16 retry-4 执行）；不改 root mount/UFS 语义；不改 display/touch/GPU；不把 MAC/私有值写入日志/仓库；不弱化现有检查/安全策略。
- **验收**：
  - `./tools/check` 全绿、`./tools/build drivers` 通过、`tools/xnu-tree verify` 通过、kernel CI 成功且 manifest validate OK；host tests/mutation 能捕获回归（如日志在 root mount 前未 flush/失败吞掉/重复输出/新增未登记开关）；源码/证据清晰说明启动时机安全性；未测真机项登记。
- **证据**：commit `167ed8a`（回填 `189bf07`）；`./tools/check` 724 项全绿；`./tools/build drivers` 12 模块 23/23（新增 `sm8150_usb_xnu_glue_host`）；`tools/xnu-tree verify` 7 patches tree `9ffd8148915a826b352238644ff4afd5b1c48235`；kernel CI run `52752763643` 成功（`kernel.macho` 14,022,664 B sha256 `66af6f55665099e5625353efea3cb677fde5699c162e911608b3e07f993c6578`、`kernel-manifest.json` 16,065 B sha256 `003b595b…` validate OK、12 模块 marker 全命中、`patch_tree_sha256=2bf2c38b…`、内核内含 `stage: bsd_init pre-root-mount`/`stage: root mounted` 等符号字符串）；host CI run `52752763880` 成功；XNU 补丁 `core/0004-start-usb-glue-before-root-mount.patch` sha256 `7a80d618…`（APSL-2.0；旧 after-root-mount 补丁/许可删除；`core/0005` 仅重导出上下文/hunk 行号）；源码-safety 依据 `pins/xnu.toml [usb]` 新增 `early_log_*` 锚点（调用点在 `bsd_init` `net_init_run()` 后、`inittodr()`/root mount 前）；`sm8150_usb_xnu_glue` additive `raphael_kernel_usb_stage()` ring 不清空/bringup 记录保留/失败仅打印不阻止 root mount；新增/扩展 15 个 mutation（7 patch + 6 xnu glue + 2 glue）与 `tests/test_usb_glue.py validate_early_log_patch`；本地 arm64e/aarch64 对象符号通过；证据 `调试记录/2026-12-30-tm1-30-early-log/`；未测/遗留：真机早期日志/UDP 5140/USB 枚举/root mount 证据留 T-M1-16 retry-4；`arm_init`/`PE_init_iokit` 之前失败仍无出口（该通道覆盖进入 `bsd_init` 后阶段）；HS PHY 供电轨/Type-C/extcon/`ue0` IPv4/DHCP/SSH 等后续真机验证。

---

### T-M1-31 — 引导链/XNU 早期阶段指示：ABL splash framebuffer 进度条（屏显）+ bringup 早期阶段色标

- **状态**：done（验收 commit `387d45c` + 回填 `891436f`；`./tools/check` 736 项全绿、`./tools/build drivers` 13 模块 24/24、`tools/xnu-tree verify` 7 patches tree `9ffd8148…`；kernel CI run `52764614183` 成功，`kernel.macho` 14,006,496 B sha256 `e51ed746…`、manifest validate OK、13 模块 marker 全命中、7 patches `2bf2c38b…`；splash fb 来源 pinned raphael-dts `cont_splash_region` 0x9c000000/0x02400000、面板 1080x2340、RGBA8888/32bpp/line 4320；阶段色表见 `drivers/common/early-stage/include/raphael_early_stage.h`；覆盖盲区：`start.s`/`arm_init` 在 bringup hook 前失败保持绿色、`bsd_init` 后失败停 teal 由 T-M1-30 日志补充；真机屏显观察待 T-M1-16 retry-5）
- **依赖**：T-M1-16 retry-4, T-M1-27（布局/flatten）, T-M1-30（早期 USB 日志已证明 retry-4 失败早于 bsd_init）
- **目标**：在 root mount/早期 USB 日志之前增加**屏幕阶段指示**，把 retry-5 单次启动的失败阶段定位到 boot chain 入口/校验/阶段准备/XNU 入口/`arm_init` bringup 具体步骤；不需显示驱动/不新增 boot-arg/诊断开关；不接触设备。
- **范围**：
  - 从 pinned Linux raphael/sm8150 DTS 的 reserved-memory/splash/framebuffer 描述与既有显示事实（可参考工作区旧项目文档仅作待复核线索，但必须以 pinned 文件+行号/可复核来源重新取证）确认 ABL 交接后仍有效的 splash framebuffer 物理基址/尺寸/stride/像素格式/刷新可见性；把可作为板级事实的字段来源化写入 `boards/raphael/board.toml`（如新增 `[display.early_fb]` 或合适位置，`tools/check` 校验收紧），并在 README/证据中记录来源与未验证项（不照抄旧仓代码/魔数）。
  - `boot/device`：实现最小 freestanding splash framebuffer writer（不初始化 DSI/面板、不依赖 libc/MMIO 新驱动；仅按取证基址/尺寸/格式写像素；需处理缓存/写内存可见性按证据；若基址无效/不可用优雅跳过不崩溃但记录依据）；在 boot chain 关键检查点写入**可区分且可见的纯色/条纹阶段码**：入口/header 校验通过/stage0 payload 解析通过/stage1 prepare 通过/即将跳 XNU；失败路径保持最后成功颜色（或约定失败色）；不同阶段颜色映射写入文档与常量（单一来源）+ host 可读阶段码；不新增运行开关/诊断 boot-arg，屏显作为自研引导链最小启动进度显示（后续显示子系统可替换）。
  - XNU 侧早期阶段指示：在 `raphael_kernel_bringup`（arm_init 末尾，已有 ops 映射接口/时钟/platform/cpu 阶段）通过最小方式将当前阶段更新到同一 splash framebuffer/屏幕色标（如经 HTIF/外部回调或 `map_mmio`/物理映射方式，先证明安全可达；不要新增无来源映射/延迟，不改已验收 API/行为，如确需树内小 hook 经 `tools/xnu-tree` 更新补丁并 verify/license）；在 boot_args accepted / clock-rpmh / platform / cpu / ready（或失败点）更新阶段色；覆盖 retry-4 失败早于 bsd_init 的路径，使下一次单次 boot 即能区分各阶段。若某段（如 arm_init 前/PE_init_iokit 前）无法覆盖，明确文档说明覆盖起点与剩余盲区，不伪造。
  - host tests + mutation：board facts/sources、framebuffer bounds/地址/stride/格式/像素写入（合成 framebuffer C host test）、阶段码顺序与颜色唯一性/失败色、无效/越界无写崩溃、boot chain 与 bringup 阶段映射同步、mutation 必须抓到旧行为/错色/越界/未写阶段/新增开关等缺陷；`./tools/check` 全绿、`./tools/build drivers` 通过、`tools/xnu-tree verify` 可复现、kernel CI 成功且 manifest validate OK；本地对象/符号/marker 验证。
  - 更新 `boot/device/README.md`、`boot/README.md`、相关模块 README/manifest、pins/board/`tools/check`、`docs/STATUS.md`/`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md`；不提交私有内容/大产物/旧仓代码；证据归档 `调试记录/2026-12-30-tm1-31-stage-display/`（脱敏 README/commands/evidence.json，含阶段色表与观察说明；不接触设备）。
- **非目标**：不实现完整 DSI/MDP/显示驱动/Metal/UI；不接触设备/不 `fastboot boot`/不写闪存（真机观察归 T-M1-16 retry-5）；不改 root mount/UFS/USB 已验收行为；不新增未登记 boot-arg/诊断开关/无来源数字；不弱化检查。
- **验收**：
  - `./tools/check` 全绿；boot 全部测试通过（含 splash writer/stage 映射/mutation）；`./tools/build drivers` 与 kernel CI 成功/manifest OK（如改 XNU/bringup）；`tools/xnu-tree verify` 通过（如涉及补丁）；源码/证据清楚说明 framebuffer 事实来源、阶段色表、覆盖范围与未测项；无私有内容入库。
- **证据**：commit `387d45c`（回填 `891436f`）；`./tools/check` 736 项全绿；`./tools/build drivers` 13 模块 24/24（新增 `common/early-stage:early_stage_host`）；`./boot/device/run_tests.sh` PASS；`tools/xnu-tree verify` 7 patches tree `9ffd8148915a826b352238644ff4afd5b1c48235`；kernel CI run `52764614183` 成功（`kernel.macho` 14,006,496 B sha256 `e51ed7468ea06ae2a9debec266fbdd234d5aab09e9d1eddb8ab02291b276838f`、`kernel-manifest.json` 16,855 B sha256 `de774fd9…` validate OK、13 模块 marker 全命中含 `common/early-stage`、7 patches `2bf2c38b…`）；host CI run `52764614042`/`52767403740` 成功；新增 `drivers/common/early-stage`（`raphael_early_stage_{write,fail,color}`、framebuffer bounds/stride/RGBA8888 writer、阶段色表单一来源、失败红条带）、`board.toml` 来源化 splash fb 字段、`boot/device` 阶段回调、`bringup` 在 boot_args/clock/platform/cpu/ready/失败阶段上色、`tests/test_early_stage.py` 12 项（13 源码 mutation/6 C writer mutation/9 board 负例）、扩展 bringup/device C tests、`pins/{linux-reference,xnu}.toml` 更新；证据 `调试记录/2026-12-30-tm1-31-stage-display/`；未测/遗留：未接触设备/未 boot；ABL fastboot boot 后显示管线持续扫描该 fb 仅有旧工作区历史线索（证据等级 C），待 retry-5 确认；若屏显不可见下一单变量为整段 reserved region 填充或核查 ABL scanout 地址/格式；覆盖盲区：`start.s`/`arm_init` 在 bringup hook 前失败保持绿色（BOOT_STAGE1_READY）、`bsd_init` 后失败停 teal（XNU_READY）由 T-M1-30 日志补充；未改 root mount/UFS/USB 行为/无新 boot-arg。

---

### T-M1-32 — Post-cyan 定位：boot chain 异常向量/更细阶段 + XNU arm_init 早期色标

- **状态**：done（验收 commit `63a5ccf` + 回填 `67a4030`；`./tools/check` 740 项全绿、`./tools/build drivers` 13 模块 24/24、boot 各测试通过、`tools/xnu-tree verify` 7 patches tree `eafb1b78…`；kernel CI run `52780457790` 成功：`kernel.macho` 14,006,600 B sha256 `0deb8c00…`、manifest validate OK、13 模块 marker 全命中、7 patches `5869c994…`；host CI `52780457776`/`52783422556` 成功；实现：entry.S VBAR_EL1/EL2 16 槽异常向量 + 红白异常条带 halt、stage1 绿→浅绿/失败原因底色、XNU `arm_init` 入口蓝标 `raphael_early_stage_mark_xnu_entry`（core/0001 更新，APSL-2.0）、`dc civac`/`dsb sy` 缓存维护；覆盖盲区：entry VBAR 安装前、XNU start.s 覆盖 VBAR_EL1 后到 arm_init 入口间故障保持浅绿、arm_init 蓝标后到 bringup clock 前保持蓝；未测真机，retry-6 归 T-M1-16）
- **依赖**：T-M1-16 retry-5b, T-M1-31（`387d45c`）, T-M1-24/27/30
- **目标**：定位 retry-5b 的 `cyan`（BOOT_PAYLOAD_OK）→ 黑屏/复位区间：区分 boot chain `stage1` 正常校验失败、同步异常、跳转失败，还是已进入 XNU `arm_init`/`arm_vm_init` 早期并崩溃；同时保证下一次 retry-6 可高帧率观测到阶段色。
- **范围**：
  - **boot/device 异常向量与持久失败色**：在 `entry.S` 完成栈/必要初始化后安装 EL1 异常向量（VBAR_EL1；如按证据需兼容 EL2 先说明；同步/IRQ/FIQ/SError 均进入最小 handler），异常时调用最小早期显示（可复用 `raphael_early_stage`/fail 条带或新增明确异常码色/图案）并 halt/wfe，使屏幕保持可见至 watchdog（不再立即跳到 ABL 旧 VBAR 导致瞬时黑屏）；正常校验失败与异常失败应可区分（如红色条带 vs 全屏/不同图案，写入文档与测试）；不得依赖未初始化栈/未来源寄存器；更新/新增 aarch64 汇编源码约束测试与 C host/mutation 测试（异常向量编码/VBAR 安装/异常路径不返回/不破坏正常成功路径/不新增运行开关）。
  - **boot chain 更细阶段持久化**：在 `raphael_device_stage1` 进入后、`handoff_storage`/`stage1_prepare` 关键点设置可区分的阶段色（可扩展阶段枚举/色表或复用保留色，保证文档与测试同步）；确保 `BOOT_STAGE1_READY`（绿）语义清晰（建议在 `raphael_device_stage1` 入口即设绿以确认到达 stage1，再在 prepare 成功后设另一色/蓝? 但不得与 XNU 色冲突；具体设计写清），避免瞬时色被漏采；仍是单一路径、无 boot-arg/调试开关。
  - **XNU `arm_init` 最早安全色标**：基于 pinned XNU `osfmk/arm64/start.s`/`arm_init.c` 映射证据，选择最早可安全写 framebuffer 的 C/asm 点（目标 `arm_init` 入口、`PE_init_platform`/`arm_vm_init` 之前；必须证明 MMU/映射/缓存状态允许写 `0x9c000000` splash framebuffer，或使用无破坏的映射方式），调用外部 early-stage 标记函数绘制 `XNU_BOOT_ARGS` 蓝（保留现有 bringup 蓝/后续阶段色语义，注意重复写蓝可接受但要文档说明）；若在 `arm_init` 入口无安全映射，给出证据并选择最早可安全点（例如 start.s 中 MMU on 后/arm_init 开头），明确覆盖起点与盲区。树内改动经 `tools/xnu-tree` 更新现有补丁（优先修改 `core/0001` 等已有适配补丁而非叠新补丁）并 `verify`；不得新增未登记 boot-arg/诊断开关/无来源地址/延迟；保持已验收布局/bringup/CPU/clock/UFS/USB 行为不回归。
  - host 测试/mutation：boot chain 异常向量安装与异常色持久/halt、阶段色序列与语义、正常成功路径仍跳转 XNU；XNU early marker 调用点/映射证据/顺序/失败不阻止启动（若写失败优雅跳过）；新增/扩展 `tests/test_early_stage.py`/`tests/test_boot_device.py`/`tests/test_kernel_boot_glue.py` 等，mutation 必须抓到旧行为（无 VBAR/异常瞬闪/无 XNU 早期色/错色/新增开关/错阶段）。`./tools/check` 全绿、`./tools/build drivers` 通过、`./boot/device/run_tests.sh` 等通过、`tools/xnu-tree verify` 可复现、kernel CI 成功且 manifest validate OK（记录 run ID/kernel hash/patch tree）；本地 arm64/arm64e 对象/符号/marker 检查。
  - 更新 `boot/device/README.md`、`boot/README.md`、`drivers/common/early-stage/README.md`、`drivers/board/raphael/bringup/README.md`、`pins/xnu.toml`（如需行号）、`docs/STATUS.md`/`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md`；证据归档 `调试记录/2026-12-30-tm1-32-early-stage2/`（脱敏 README/commands/evidence.json，含阶段色更新表/异常图案/覆盖点/高帧率观测建议）；不提交私有内容/大产物/旧仓代码。
- **非目标**：不接触设备/不 `fastboot boot`/不写闪存（retry-6 归 T-M1-16）；不改 framebuffer 物理事实（除新增证据需来源化）；不实现更早（start.s 之前）诊断；不改 root mount/UFS/USB 已验收语义；不产生无来源延迟/重试/诊断开关；不弱化检查。
- **验收**：
  - `./tools/check` 全绿；boot 全部测试通过；`./tools/build drivers` 通过；`tools/xnu-tree verify` 可复现；kernel CI 成功（若改 XNU）且 manifest validate/marker 通过；新增测试/mutation 能抓到缺失异常向量/异常瞬闪/无 XNU 早期色/旧阶段色等缺陷；来源/映射/覆盖盲区记录完整；无私有内容入库。
- **证据**：commit `63a5ccf`（回填 `67a4030`）；`./tools/check` 740 项全绿；`./tools/build drivers` 13 模块 24/24；`boot/device/run_tests.sh` 与 boot/{menu,stage0,uefi,darwin,e2e,device} 通过；`tools/xnu-tree verify` 7 patches tree `eafb1b787852026dd34ac404b4e71c207633fc88`；kernel CI run `52780457790` 成功（`kernel.macho` 14,006,600 B sha256 `0deb8c00b12cdacad0d01f97a6bc7fdeb59583567dd6fbb29c3d53563fe9239e`、`kernel-manifest.json` 16,855 B sha256 `9870f02e…` validate OK、13 模块 marker 全命中、7 patches `5869c994…`）；host CI run `52780457776`/`52783422556` 成功；设备链 `raphael_device_chain.bin` 21,312 B sha256 `1a2b8f56…`（entry `0xc8`、stage1 `0x1070`、span `0xd3b0`、vectors `0x4800` 2KiB 对齐）；新增 `boot/device/arch/aarch64/entry.S` VBAR_EL1/条件 VBAR_EL2 16 槽路由/不返回/wfe halt/静态栈重置、`linker.ld` vectors 段、early-stage `mark_xnu_entry`/`write_xnu_entry`/`fail_reason`/`exception`/缓存维护、XNU `core/0001` 在 `arm_init` 入口蓝标调用（patch sha256 `08564d1d…`）；测试/mutation 新增 348 行 early-stage/122 行 boot_device/84 行 kernel_boot_glue 等；证据 `调试记录/2026-12-30-tm1-32-early-stage2/`；未测/遗留：未接触设备/未 boot；覆盖盲区（entry VBAR 安装前极小窗口；EL2 进入时 XNU start.s 仅配 EL1 sysregs、VBAR_EL2 可捕获但未实机验证；EL1 进入时 XNU start.s 覆盖 VBAR_EL1 为自带 LowExceptionVectorBase，jump→arm_init 入口间故障保持 `BOOT_STAGE1_PREPARED` 浅绿至 watchdog；arm_init 蓝标后至 bringup clock 之间仍蓝；未实现比 arm_init 入口更早诊断）；未改 root mount/UFS/USB 语义/无新 boot-arg；真机阶段观察归 T-M1-16 retry-6。

---

### T-M1-33 — 引导链异常诊断/修复：BGRX 色序修正 + 异常故障码屏显（vector/ESR/ELR/FAR/阶段）与早期异常根因排查

- **状态**：done（验收 commit `edf9928`；`./tools/check` 752 项全绿、`./tools/build drivers` 13 模块 24/24、boot 全部 tests 通过、`tools/xnu-tree verify` 7 patches tree `eafb1b78…` 未改 XNU；根因：MMU-off Device-nGnRnE VM 内存未对齐多字节访问产生 alignment fault，旧链 32 条 LDUR/STUR、首条在 `raphael_stage0_prepare()` `0x80081420: ldur x9,[sp,#0xc]`；修复 `-mstrict-align` + freestanding `device_mem.c` memcpy/memset/memmove + 链接 ELF 未对齐扫描回归；BGRX 色序：pinned `splash.h` MDP_BGR_888 + retry-6 证据，`board.toml [display].early_fb_pixel_format="bgrx8888"`，early-stage 逻辑 RGB→BGRX word（red `0xffff0000` 等）；异常页：entry.S 各槽 `mov x0,#slot` + EL1/EL2 ESR/ELR/FAR/SPSR + 白底 12×20 黑白格 30B record magic RFLT/version/slot/stage/EL/ESR/ELR offset/FAR/SPSR/CRC16 + `tools/decode-stage-fault.py`（PPM/PGM/JPEG/PNG、crop/auto-rotate/threshold/CRC/JSON/错误）；新 chain 25,440 B `dcc1f1cc…`/镜像 5,742,592 B `7b17ad20…` 双构建一致/`boot/pack validate`/manifest errors=[]；测试新增 `test_stage_fault_decode.py` 11 项 + 扩展 early_stage/boot_device/early C tests/mutation；证据 `调试记录/2026-12-30-tm1-33-boot-exception/`；未测：真机故障页可见性/相机解码与新链启动效果待 retry-7；覆盖盲区：entry VBAR 安装前极小窗口与 XNU start.s 覆盖 VBAR 后低向量盲区不变）
- **依赖**：T-M1-16 retry-6, T-M1-32（`63a5ccf`）
- **目标**：先修复阶段色可读性（实测 BGRX 色序），再把 retry-6 的 boot chain 早期异常（`BOOT_ENTRY` white 后、`BOOT_HEADER_OK` 前）的故障现场编码到屏幕，并尽可能在主机侧定位/修复根因，使下一次单次 retry-7 可确定失败指令/异常类型；不接触设备、不执行 fastboot。
- **范围**：
  - **色序修正/证据化**：根据 retry-6 证据（异常图案代码写 FAILURE 红 word `0xff0000ff` 但屏幕实测蓝 RGB≈(0,15..49,210..255)；pre-boot 相机红色正常）与 pinned/板级显示格式证据，确认实际 ABL splash 扫描字节序（推断 BGRX/BGRA；如可进一步从 MDP/fbdev 文档/DTS 证实），修正 `drivers/common/early-stage` 像素写入/颜色定义或 board/pins 事实，使逻辑阶段色在屏幕显示正确（白/黄/青/绿/浅绿/蓝/洋红/橙/紫/青绿/红与失败原因色），并更新之前阶段推导说明（retry-5b observed cyan 实为 BOOT_HEADER_OK；retry-6 exception bands 颜色语义）；更新 `board.toml`/`pins`（来源需证据 `evidence:2026-12-30-m1-ram-smoke/retry-6` 或文档）/`tools/check`/stage header/README/测试/mutation，确保色表与显示顺序单源。
  - **异常故障码屏显**：改 `boot/device/arch/aarch64/entry.S` 异常向量入口保留/传递 vector 槽索引，handler 在调用 C 前保存/读取 `ESR_EL1`、`ELR_EL1`、`FAR_EL1`（可用 `SPSR_EL1` 如需；不破坏栈对齐、不依赖被破坏寄存器；确保在 EL1/EL2 正确读取对应寄存器；如异常发生在 EL2 则读 EL2 对应并按证据）；C 报告函数记录最近阶段（`device_current_stage` 等）并把 `vector / ESR / ELR / FAR / stage` 编码为**可机读、抗相机缩放**的屏幕图案（例如分区域黑/白或红/白大块二进制矩阵/码条；需设计确定布局、每字段位数/行数/颜色、校验/同步标志，便于 Python 图像分析解码）；新增主机解码工具（如 `tools/decode-stage-fault.py` 或 tests 内函数）用于对关键帧做解码；不得新增 boot-arg/运行开关/私有值；文档化图案布局/解码方法/阶段色表。（如果实装后屏幕能直接显示 CRC/编码，说明如何读取；不要求真实字体。）
  - **根因排查/可能修复**：用当前源码/ELF 反汇编/host 模拟检查 retry-6 新链在 `BOOT_ENTRY` 后为何异常（重点：T-M1-32 引入的 `entry.S` 变化/vectors 节布局/链接脚本/栈/BSS/异常向量表、`raphael_device_main`→`validate_header` 路径；对照 retry-5b 链与新链 diff/ELF symbols/sections/机器码；如发现明确主机可证 bug（如 VBAR/对齐/链接地址/异常向量表槽位/栈/代码布局等）修复并加入回归测试；若无法主机证，只交付故障码诊断，明确下一步 retry-7。检查 retry-6 中 `BOOT_ENTRY` white 后无 `BOOT_HEADER_OK` 是否因 header 校验失败路径/异常/编译器代码布局，不臆测。）
  - host tests/mutation：BGRX 色序（逻辑色→实际像素 word/观察色映射、白/红/蓝/黄/青样本）、阶段表/失败原因/异常 pattern；异常上下文保存/向量槽索引/EL1/EL2 读取/故障码编码/解码工具 roundtrip/坏图/截断拒绝；mutation 必须抓到旧色序/无 ESR/ELR/槽索引错误/解码错误/新增开关等；boot/device/run_tests.sh、相关 tests、`./tools/check` 全绿；tools/xnu-tree verify 不回归（若未改 XNU 则记录 7 patches 不变）；若改动 boot/device 需要真实 kernel artifact 重建单变量镜像？可选（retry-7 用新 boot chain + 当前 kernel CI artifact `0deb8c00…`；不接触设备）。
  - 更新 `boot/device/README.md`、`boot/README.md`、`drivers/common/early-stage/README.md`、`pins/xnu.toml`（如行号）、`docs/STATUS.md`/`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md`；证据归档 `调试记录/2026-12-30-tm1-33-boot-exception/`（脱敏 README/commands/evidence.json，含故障码图案/解码示例/色序修正证据/根因分析或阻塞）；产物仅 gitignored；不提交私有/大产物/旧仓内容。
- **非目标**：不接触设备/不 `fastboot boot`/不写闪存（retry-7 归 T-M1-16；设备当前 halt 需用户长按电源+音量下 10–15s 重进 fastboot）；不改 framebuffer 物理基址/尺寸证据除非有新来源；不改 EL/安全状态/启动协议（除必要异常处理）；不新增未登记 boot-arg/诊断开关/无来源延迟/重试；不改 root mount/UFS/USB 已验收语义；不弱化检查/安全策略；若需要真机才能解码下一步则明确交付诊断镜像/方法。
- **验收**：
  - `./tools/check` 全绿；boot 相关 run_tests 通过；`./tools/build drivers` 不回归；`tools/xnu-tree verify` 可复现（若涉及）；新增测试/mutation 能抓到色序错误/无故障码/坏上下文/解码失败；BGRX 色序与故障码布局文档/解码工具可用；若找到并修复根因需附证据/回归测试，否则明确记录分析结论与 retry-7 解码步骤；无私有内容入库。
- **证据**：commit `edf9928`；`./tools/check` 752 项全绿；`./tools/build drivers` 13 模块 24/24；`./boot/{device,menu,stage0,uefi,darwin,e2e}/run_tests.sh` 全 PASS；`tools/xnu-tree verify` 7 patches tree `eafb1b787852026dd34ac404b4e71c207633fc88`；单变量镜像重建（kernel `artifacts/kernel-ci/run-52780457790/kernel.macho` `0deb8c00…` + ADT raw `c474ea…` 注入 `9130c8a4…` + FDT `12e9f21d…` + 新链）：chain 25,440 B sha256 `dcc1f1ccd3e7947d82996056e64dbe65d54cacdf85e65bbbdd9ba82f68a7a464`（ELF `179ba503…`/JSON `2b9ff1d5…`，entry `0xc8`/stage1 `0x1600`/span_end `0xe3e0`），镜像 `artifacts/m1-boot-exception-diag/boot-daily/boot-raphael-daily-device-0.1.0.img` 5,742,592 B sha256 `7b17ad20594b145859df1cc171c5e7849b6cfb0c26dd23a6b8cce6b21ea9bb64`、manifest sha256 `600b4b4d…`，双构建字节一致、`boot/pack validate` OK、`validate_boot_manifest` errors=[]；关键改动：`boot/device/build.py` `-mstrict-align`、`boot/device/src/device_mem.c`、`entry.S` 槽索引+EL1/EL2上下文+故障页调用、`device_main.c` 故障记录、`drivers/common/early-stage` 逻辑RGB/BGRX 编码+故障页/CRC/格点、`board.toml` `early_fb_pixel_format="bgrx8888"`、`pins/linux-reference.toml` `splash.h`、`tools/decode-stage-fault.py`、`tests/test_stage_fault_decode.py` 11 项；证据 `调试记录/2026-12-30-tm1-33-boot-exception/`；未测/遗留：retry-7 真机验证 BGRX 阶段色/故障页相机解码/新链是否越过 header/payload/stage1 入 XNU；覆盖盲区不变；未改 root mount/UFS/USB 语义/无新 boot-arg。

---

### T-M1-34 — XNU `start.s` 最早阶段色标（BGRX 新 kernel）+ XNU 早期停滞定位

- **状态**：done（验收 commit `bf9235d` + 回填 `61f5104`；`./tools/check` 755 项全绿、`./tools/build drivers` 13 模块 24/24、boot 全部 tests PASS、`tools/xnu-tree verify` 7 patches tree `d3298bf3…`、core/0001 sha `723dc0b3…`；kernel CI run `52820958881` 成功：`kernel.macho` 14,023,024 B sha256 `10fd7006…`、manifest validate OK、13 模块 marker 全命中；host CI `52820958854` 成功；关键修正：`osfmk/arm64/start.s` 带 `optional nos_arm_asm config_pmap_ppl` 未在 VMAPPLE/KDK 编译、darwin-xnu-build `patches/15.0/link_kdk.patch` force-load Apple KDK `libVMAPPLE` 提供 `start.o`；实现 `osfmk/arm64/raphael_start.s` 入口 stub + `files.arm64`/`makedefs/MakeInc.def:723-727` 将 ARC64 entry 设为 `_raphael_start`，MMU/cache off 仅用 x9/x10/w11 写 BGRX 玫瑰 `XNU_START_ENTRY #ff0080`（word `0xffff0080`，覆盖 `[0x9c000000,0x9c9a3f80)`）保留 x0/寄存器/SP/EL/DAIF 后 `b __start`；early-stage 增 `XNU_START_ENTRY=5` 无死色；arm_init 蓝标保留；新 device 镜像 `artifacts/m1-xnu-start/boot-daily-run1/...` 5,742,592 B sha256 `bf0ca5bd…`/manifest `11690533…`（entry offset `0x3eae68`/virt-base `0xfffffe0006f74000`/top `0x80e34000`，双构建/校验通过）；反汇编确认 LC_UNIXTHREAD pc `0xfffffe00073eee68` = `_raphael_start`；覆盖盲区：KDK 预编译 `start.o` 内部 page table/MMU-on 子阶段不可插桩；设备 retry-8 待用户长按恢复 fastboot 后派发）
- **依赖**：T-M1-16 retry-7, T-M1-33（`edf9928`）, T-M1-32
- **目标**：定位 retry-7 的 XNU 早期停滞（boot chain 到达 `BOOT_STAGE1_PREPARED` 并跳 XNU，但无 XNU `arm_init` marker/bringup 色/日志）。重建含 T-M1-33 BGRX early-stage 的最新 kernel，并在 XNU `start.s` 最早安全点加入可区分阶段色标，覆盖 `start.s` 接管 `VBAR_EL1` 后的低向量/启动映射盲区；不接触设备。
- **范围**：
  - 用当前 HEAD 重建 kernel CI（先确保 `early-stage` 逻辑/BGRX 色表、`-mstrict-align` 兼容等编译入 kernel；核对新旧 `kernel.macho` 哈希/标记，旧 T-M1-32 kernel `0deb8c00…` 未含 T-M1-33 BGRX 修改，不能再用于颜色判定）。
  - 基于 pinned XNU `osfmk/arm64/start.s`（`_start`/`start_first_cpu`/`common_start`/`arm_init` 调用、bootstrap 映射/MMU/caches/VBAR 设置）、`osfmk/arm/arm_init.c`/`pe_init.c` 证据，在 `start.s` 路径最早已可安全写 splash framebuffer 的点增加外部分阶段色标（例如：XNU `start.s` 入口（物理/MMU off 状态需确认安全写入/缓存/栈/寄存器保存，不能破坏 boot_args 或启动寄存器）；bootstrap 映射/MMU 切换完成点；arm_init 入口已有 marker 可保留/重设颜色），颜色从 early-stage 表新增/选择与 boot chain/bringup 阶段不混淆的明确色（BGRX 正确映射；全部有文档/测试）。证明每个 marker 点在 pinned XNU 映射/缓存状态下的安全性（物理 vs V=P/KVA 映射、cache clean 等）；不能在 MMU off 时使用未对齐访问/C 静态数据/栈越界；若某点无法安全写，选最早安全替代点并在文档/证据说明覆盖盲区。
  - 树内改动经 `tools/xnu-tree` 管理（优先在现有 boot 适配 patch `core/0001` 增加 start.s hook/更新，或按项目规范最小新 patch；必须 `verify` 可复现，带 `.license`/series，不改无关 XNU 行为/不新增 boot-arg/诊断开关/无来源延迟/重试）。
  - 新增/扩展 host tests/mutation（接入 ./tools/check）：start.s marker 插入位置/顺序/寄存器保护/boot_args 不变/颜色 BGRX/新增颜色表与文档一致/无新启关/ELF/对象符号/现有 bringup/early-stage 测试不回归；启动路径失败不静默跳转/不改输出等既有语义保持；本地 arm64e `-mkernel` 对象/符号/marker 检查；kernel CI 成功且 manifest validate OK（记录 run ID、kernel/manifest sha256、patch tree hash）。
  - 更新 `pins/xnu.toml` 行号引用、`drivers/common/early-stage/README.md`/`boot/device/README.md`/`boot/README.md`、`docs/STATUS.md`/`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md`；证据归档 `调试记录/2026-12-30-tm1-34-xnu-start-markers/`（脱敏 README/commands/evidence.json，含阶段色更新表/marker 点源码证据/覆盖盲区/retry-8 观测指引）；产物仅 gitignored；不提交私有/大产物/旧仓内容。
- **非目标**：不接触设备/不 boot/不写闪存（retry-8 归 T-M1-16；当前设备浅绿 halt 由用户长按电源+音量下 10–15s 恢复）；不改 boot chain/framebuffer 基址事实（除来源化）；不做 A12 之前无依据硬件初始化/延迟；不改 XNU 正常启动语义/root mount/UFS/USB；不弱化检查/安全策略。
- **验收**：
  - `./tools/check` 全绿、`./tools/build drivers` 不回归、boot tests 通过、`tools/xnu-tree verify` 可复现、kernel CI 成功且 manifest validate OK（含新 marker/模块）；新增测试/mutation 能抓到缺失/错序 marker/未保护 boot_args/错色/新开关等；新 kernel 构建哈希/CI run 明确；文档与证据完整；无私有内容入库。
- **证据**：commit `bf9235d`（回填 `61f5104`）；`./tools/check` 755 项全绿；`./tools/build drivers` 13 模块 24/24；`./boot/{device,menu,stage0,uefi,darwin,e2e}/run_tests.sh` 全 PASS；`tools/xnu-tree verify` 7 patches tree `d3298bf34da52ed999838c874e2724a39b8222ff`、core/0001 sha256 `723dc0b3e50eda2e0a798670807f24a4812d55f8879d678626244a76318c24e2`、series hash `60511bc5…`；kernel CI run `52820958881` 成功（`kernel.macho` 14,023,024 B sha256 `10fd7006c0fdda856fdbdff5943ca837621e5269772143a2d2754e13d7bb091e`、`kernel-manifest.json` 16,855 B sha256 `076f375b…` validate OK、13 模块 marker 全命中）；host CI `52820958854` 成功；新 device 镜像 `artifacts/m1-xnu-start/boot-daily-run{1,2}/boot-raphael-daily-device-0.1.0.img` 5,742,592 B sha256 `bf0ca5bdeb9b8b2b6ae1e3cc292b9f4a6cfc3d0ea3d6b3504c7584344dd2bb96`、manifest 23,197 B sha256 `116905338f57c8c8b85f92ed8a95dbb87767111a77bc2534697233405c5cf735`、run1/run2 字节一致、`boot/pack validate` OK、manifest errors=[]；xnu-entry-offset `0x3eae68`、xnu-virt-base `0xfffffe0006f74000`、xnu-top-of-kernel-data `0x80e34000`；证据 `../调试记录/2026-12-30-tm1-34-xnu-start-markers/`；未测/遗留：设备 side retry-8 观察浅绿→玫瑰→蓝→bringup 色；若停玫瑰则卡在 KDK `start.o` 内（源码不可细分）；若 12×20 故障页则 VBAR 改写前异常可解码；设备当前浅绿 halt 需用户长按电源+音量下 10–15s。

---

### T-M1-35 — 裸机 RAPHAEL XNU 机器配置（去 KDK/VMAPPLE）与无 KDK 内核构建

- **状态**：done（实现 `245a1e9`，kernel CI run `52875929901` 成功；证据回填 `95b4139`；主控验收 2026-12-31）
- **依赖**：T-M1-16 retry-8, T-M1-34（`bf9235d`）, T-M1-33（`edf9928`）
- **根因（已取证）**：
  - retry-8 真机到达 `XNU_START_ENTRY` 玫瑰（`_raphael_start` 执行）后稳定停留，无 `arm_init` 蓝/无故障页/无日志。
  - 反汇编 kernel CI run `52820958881`：`_raphael_start` → `__start`（`0xfffffe000727e488`）→ KDK `start_first_cpu`（`0xfffffe000728005c`）建立 bootstrap 页表后，在 `0xfffffe0007280318` `movz x0,#0xc100,lsl #16`（`VMAPPLE_PAC_SET_INITIAL_STATE 0xC1000000`）`0xfffffe000728031c` `hvc #0`、`0xfffffe0007280320` `cbnz x0,.` 自旋；即 `osfmk/arm64/pac_asm.h:145-162` `PAC_INIT_KEY_STATE` 在 VMAPPLE `CPU_HAS_APPLE_PAC`+`HAS_PARAVIRTUALIZED_PAC`（`pexpert/pexpert/arm64/VMAPPLE.h:36-37`）下调用 Apple VMAPPLE EL2 PAC 服务。SM8150 裸机无此 EL2 服务；且 `cswitch.s`、`machine_routines_apple.c`、`pac_asm.h`、`arm64_hypercall.c` 等后续运行期也依赖 VMAPPLE HVC；`MACHINE_CONFIG=VMAPPLE` 还定义 `APPLEVIRTUALPLATFORM=1` 并由 KDK `libVMAPPLE.os.RELEASE.a` 提供 `start.o`/pmap/asm（`osfmk/conf/files.arm64` 的 `optional nos_arm_asm`/`nos_arm_pmap` 未编译，`darwin-xnu-build` `link_kdk.patch` force-load）。因此 VMAPPLE KDK 内核结构性不适用于 raphael 裸机，不能靠再补色标绕过。
- **目标**：在 pinned XNU 树内新增并启用一个**裸机 RAPHAEL 机器配置**（建议名 `RAPHAEL`，配置 `config/MASTER.arm64.raphael`），用 `nos_arm_asm`+`nos_arm_pmap` 从开源 XNU 源码编译 arm64 启动/异常/上下文切换/pmap 等对象，不 force-load KDK，不启用 `VMAPPLE`/`APPLEVIRTUALPLATFORM`/`HAS_APPLE_PAC`/`HAS_PARAVIRTUALIZED_PAC`；让 `.github/workflows/kernel.yml` 使用该机器配置成功构建/链接出 `kernel.macho` + `kernel-manifest.json`，入口改由开源 `start.s` 路径执行且无 VMAPPLE PAC HVC，入口/arm_init 阶段色标继续可用；不接触设备。
- **范围**：
  - **XNU 树内配置/补丁（经 `tools/xnu-tree`，最小 patch，全部 `.license`/series/verify 可复现）**：
    - 新增 `config/MASTER.arm64.raphael`（doconf `-soc raphael -platform MacOSX` 优先命中；按 XNU 11215 源码与 `board.toml` 事实配置，保留 `config_pmap_ppl`、`nos_arm_asm`、`nos_arm_pmap`、内置 `raphael_hfs`/root/UFS/USB/boot-metadata 等现有 core 补丁所需选项；从 `MASTER.arm64.MacOSX` 或 `MASTER.arm64.iPhoneOS` 逐项取证移植，不复制旧仓/不引入无依据选项）。
    - 新增 `pexpert/pexpert/arm64/RAPHAEL.h`（或约定命名）并在 `board_config.h` 条件包含、`pexpert/pexpert/arm64/Makefile` 头列表登记；按 XNU 11215 源码逐项给出最小必要定义（建议参考 hackios-raphael 的 BCM2837 仅作方法线索并逐项复核 11215：不定义 `VMAPPLE`/`APPLEVIRTUALPLATFORM`/`CPU_HAS_APPLE_PAC`；评估 `NO_MONITOR`/`NO_ECORE`/`__ARM_PAN_AVAILABLE__`/`__ARM_16K_PG__`/`__ARM64_PMAP_SUBPAGE_L1__`/`MAX_CPUS=8`/`MAX_CPU_CLUSTERS` 等来源与影响；`HAS_GIC_V3`/`ARM_ARCH_TIMER`/串口等若本任务不实现完整中断驱动则只选能编译并安全走到 `arm_init`/bringup 的最小集合，长延迟项登记后续任务，不得静默破坏）。
    - `makedefs/MakeInc.def`：`SUPPORTED_ARM64_MACHINE_CONFIGS` 加 `RAPHAEL`；`MACHINE_FLAGS_ARM64_RAPHAEL = -DARM64_BOARD_CONFIG_RAPHAEL ...`（CPU/arch 选项按 SM8150 Cortex-A76/A55/ARMv8.2 及 Xcode clang 可接受性取证，不引入 Apple PAC/SME 指令依赖）；评估 `MakeInc.top` 默认值/`ARCH_STRING_FOR_CURRENT_MACHINE_CONFIG`（无 EDM 时默认 `arm64e` 路径与 `-mkernel` 外部模块 ABI 一致性）。
    - 处理开源编译缺口：`osfmk/conf/files.arm64` 中 `optional nos_arm_asm config_pmap_ppl` 的 `amcc_rorgn_*.c` 在开源 tag 缺失（仅 KDK 提供）；对非 KDK 裸机配置做最小且可解释的文件列表处理（如删除/条件化这几个缺失条目，注明来源与 Apple 配置不受影响）；核对 `start.s`/`locore.s`/`cswitch.s`/`machine_routines_asm.s`/`pcb.c`/pmap 等开源对象与 11215 头文件/`-arch arm64e` 的编译兼容，必要时最小补丁（不新增 boot-arg/开关/延迟）。
    - **入口与色标**：开源 `osfmk/arm64/start.s` 编译后，将 T-M1-34 的玫瑰 `XNU_START_ENTRY` 最早安全色标放回开源启动路径（在 `_start`/`start_first_cpu` 最早已可写物理 framebuffer 处，保持仅 scratch、保护 x0 boot_args/其余寄存器/SP/EL/DAIF，BGRX `#ff0080`/`0xffff0080`），并移除不再需要的 `raphael_start.s`/`_raphael_start` 入口覆盖（除非有源码证据必须保留；规则：一条路径、无死代码/死补丁）；保留 `arm_init` 入口蓝标与既有 bringup 色。确认 `osfmk/arm64/start.s` 的开源 PSCI/异常向量等不引入 VMAPPLE HVC（PSCI 仅 CPU_OFF/周期性路径；`PACM`/PAC 宏不得启用）。
    - **不得修改 darwin-xnu-build pin**；若 build.sh 对非 VMAPPLE 机器配置存在硬编码（输出路径 `kernel.release.<machine>`、KDK 环境、SDKROOT 等）且无法在 XNU 树内/工作流中解决，先停下报告主控，不擅自改 pin。
  - **CI/manifest**：`.github/workflows/kernel.yml` 的 `MACHINE_CONFIG` 改为新配置（如 `RAPHAEL`），收集路径同步（`build/xnu.obj/kernel.release.raphael`）；kernel/manifest.py 与测试支持/校验新机器配置（`build.machine_config`、xnu pin 不变、13 模块 marker 全命中）；如需 workflow 变更先确认 gh token 具备 workflow scope（以往 push workflow 曾受限，若 push 被拒按代理/权限处理并在报告注明）。
  - **测试/mutation（接入 `./tools/check`）**：更新被 VMAPPLE 假设锁定的测试（如 `tests/test_early_stage.py` 的“开源 start.s 不编译不得打补丁”断言、`tests/test_kernel_boot_glue.py`、`tests/test_kernel_manifest.py`、pins 校验）；新增断言覆盖：新机器配置存在且被 kernel workflow/manifest 使用；配置含 `nos_arm_asm`/`nos_arm_pmap` 且不含 `VMAPPLE`/`APPLEVIRTUALPLATFORM`/`HAS_PARAVIRTUALIZED_PAC`；dxb `link_kdk` 过滤器不含新配置；`files.arm64` 缺文件处理与开源 start.s 编译接线；start.s 入口色标位置/寄存器保护/BGRX/无栈/无 load/无 HVC/PAC；arm_init 蓝标/bringup 色不回归；mutation 能抓到缺失配置/仍启用 VMAPPLE/PAC 宏、入口色标错色/破坏 x0、入口仍指 KDK stub、workflow 仍编 VMAPPLE、manifest 机器配置不符等。本地 arm64e 编译/对象符号检查。
  - **验证/验收**：
    - `./tools/check` 全绿（更新后总项数）、`./tools/build drivers` 13 模块 24/24、boot 全部 tests PASS、`tools/xnu-tree verify` 可复现（记录 patch 数/series hash/tree hash/相关 patch sha256）。
    - kernel CI 成功且 `kernel/manifest.py validate` OK：记录 run ID、`machine_config`、`kernel.macho`/`kernel-manifest.json` sha256/大小、13 模块 marker 全部命中、patch tree hash；**反汇编取证**：LC_UNIXTHREAD pc 指向开源 `start.s` 入口（或最小入口色标点），`start_first_cpu`/Early path 含预期 `XNU_START_ENTRY` 写屏指令与 BGRX 常量、无 `0xC1000000`/`hvc #0` VMAPPLE PAC 调用、无 KDK `start.o` 字符串/符号依赖（如可判断）；arm_init 蓝标/`raphael_kernel_bringup` 符号存在；记录新 kernel flat 布局是否变化（按加载器仅依赖 Mach-O 段/入口，若入口 offset/size 变化需在证据中给出 rebuild 参数）。
    - 更新 `pins/xnu.toml`（新机器配置/start.s 源码锚点/行号）、`kernel/subsystems/*/manifest.toml`、`docs/STATUS.md`、`docs/SUBSYSTEMS.md`、`boot/README.md`/`drivers/common/early-stage/README.md` 相关观测链说明；**不改 `docs/TASKS.md`**；证据归档 `../调试记录/2026-12-31-tm1-35-baremetal-xnu-config/`（脱敏 README/commands/evidence.json，含配置选择依据/编译缺口处理/CI 结果/反汇编/retry-9 观测指引）；产物仅 gitignored；不提交私有/大产物/旧仓内容。
- **非目标**：不接触设备/不执行 fastboot/不写闪存（retry-9 归 T-M1-16；设备当前玫瑰 halt 由用户长按电源+音量下 10–15s 恢复）；不改 `boot/` 引导链布局/ADT/boot_args 契约；不实现完整 GICv3/定时器/中断/UFS/USB 驱动（若编译必须的桩按源码证据最小处理并登记后续任务）；不启用 DEVELOPMENT 配置；不弱化检查/安全策略；不新增未登记 boot-arg/开关/无来源延迟/重试。
- **验收**：
  - 新裸机 RAPHAEL 机器配置被 CI 用于产出可加载 `kernel.macho`（无 KDK/VMAPPLE HVC），开源启动入口色标 + arm_init 蓝标保留；测试/mutation 能抓到回归；文档/证据完整；`./tools/check`、drivers、boot tests、`tools/xnu-tree verify`、kernel CI 全绿。
- **证据**：验收后由主控回填 commit、CI run、kernel/manifest/patch/tree 哈希、反汇编证据与证据路径。

---

### T-M1-待决/风险登记

- **设备基线已补**：`T-M1-PRE-01` 已验收（commit `bf254e9`，设备 USB CDC-ECM/fastboot 只读采集，未写闪存）；`T-M1-16` 仍需在设备可用且获得用户明确确认后执行 `fastboot boot` RAM 验证；2026-12-30 已在用户确认下完成主机侧镜像构建/校验，首轮因 T-M1-27 两项布局阻塞未 boot，T-M1-27 验收后 retry-1 一次 boot 返回 OKAY 但 ABL 未完成镜像交接（UDP 0 包/USB 未枚举，仍 fastboot；未写闪存），待 T-M1-28 修复后再单次重试。
- **T-M1-16 retry-9/retry-10 进展（2026-12-31）**：T-M1-35 `245a1e9` 验收（kernel CI `52875929901`，开源 start.s 入口，`hvc=0`/无 PAC/无 KDK）；`boot/adt` CPU facts 修复 `2ba34b7`（timebase 19200000、8 CPU、MPIDR、cpu0 max 1785600000，保留 usb MAC 注入）；retry-9 镜像 `9a71b57d…` 单次 RAM boot（0.284 s OKAY）：boot+5.93 s 白 `BOOT_ENTRY`→boot+6.83 s 玫瑰 `XNU_START_ENTRY` 稳定到 +25 s 及 post-run，无蓝/bringup/故障页/新 USB/UDP 0，设备玫瑰 halt offline；静态分析定位开源 `start.s` `create_l2_block_entries` 32 MiB L2 block 映射要求 `kernel_base` 与 `kernel_text_vmaddr` 块内偏移一致（旧 `0x90000` vs `0x1004000`），MMU-on 后 `ret` 到 `arm_init` KVA 物理地址错位；修复 `1d515c6`：`layout.py` 自动 padding 至同余 + `integrate.py` manifest 校验 + 测试/README；retry-10 镜像 5,718,016 B `24e33504…`（flat 30,261,248 B，compressed 4,988,091 B，manifest errors=[]，chain `836eea40…`、ADT `6e7fac5d…`、kernel `590949c0…`）已就绪；等用户按电源+音量下 10–15 s 重进 fastboot 后执行 retry-10。证据 `../调试记录/2026-12-30-m1-ram-smoke/retry-9/`。
- **T-M1-16 阻塞/进展（2026-12-30/31）**：T-M1-27 `50d3c17` 修复布局/flatten；retry-1 无 FDT→OKAY 无交接；retry-2 base FDT→Load Error；retry-3 RAPHAEL FDT（`b77ecb5`/`6c81236`）ABL 接受并离开 fastboot，但 post-handoff 复位回持久旧 iOS 无新日志；T-M1-30 `167ed8a`/`189bf07` 将 USB/log sink 提前到 `bsd_init` root mount 前；retry-4（`fa54f2a`）仍无任何新内核 USB/UDP 日志；T-M1-31 `387d45c`/`891436f` 加 splash 阶段色标；retry-5 摄像头未入镜；retry-5b（`ae39b13`）white→cyan→black（BGRX 复核 cyan=BOOT_HEADER_OK）；T-M1-32 `63a5ccf`/`67a4030` 加异常向量/阶段色/XNU arm_init 蓝标；retry-6（`38d229a`）捕获 BOOT_ENTRY→VBAR 异常条带并 halt；T-M1-33 `edf9928` 根因=MMU-off 未对齐访问 alignment fault → `-mstrict-align`+`device_mem.c`，修正 BGRX 色序并新增异常故障页+`tools/decode-stage-fault.py`；retry-7（`1c7aeed`）用修复链单次 boot 到达稳定浅绿 `BOOT_STAGE1_PREPARED` 并跳 XNU（无故障页/bringup/日志）；T-M1-34 `bf9235d`/`61f5104` 发现开源 start.s 在 VMAPPLE/KDK 未编译（KDK 提供 start.o），新增 `raphael_start.s` 入口 stub `_raphael_start` 写玫瑰 `XNU_START_ENTRY` 后跳 KDK `__start`，保留 arm_init 蓝标，新 kernel CI `52820958881`/`kernel.macho` `10fd7006…`、新镜像 `bf0ca5bd…` 已验收；retry-8（`9f96459`）用该镜像单次 RAM boot 实测玫瑰 `XNU_START_ENTRY` 稳定 >2.4min（`_raphael_start` 真机执行），无 arm_init 蓝/故障页/日志/USB，fastboot 0.281s OKAY、无新 USB/UDP 0 包；反汇编 kernel 定位 KDK `start_first_cpu` 在 `0xfffffe0007280318` `movz x0,#0xc100,lsl #16`/`0xfffffe000728031c` `hvc #0`（`VMAPPLE_PAC_SET_INITIAL_STATE`）`cbnz x0,.` 自旋（`pac_asm.h` `PAC_INIT_KEY_STATE`，VMAPPLE `HAS_PARAVIRTUALIZED_PAC` 需 Apple EL2 服务；SM8150 裸机无，且 cswitch/machine_routines_apple 等后续也有 HVC）→ VMAPPLE KDK 内核结构性不适用；设备当前玫瑰 halt 需用户长按电源+音量下 10–15s 恢复 fastboot；现派发 `T-M1-35` 裸机 RAPHAEL 机器配置/去 KDK，完成后 retry-9；host USB ECM 临时 NM profile 可绑定 UDP 5140（已规避无 sudo/CAP_NET_ADMIN）。
- **SSH/recovery 载荷（已决定延后）**：用户 2026-12-28 决定把 SSH/recovery 用户态载荷（原 `T-M1-15`）延后至 M2；`docs/ARCHITECTURE.md` M1/M2 里程碑与 M1 Gate 已同步（M1 不含 SSH）。M2 已拆分为 `T-M2-01`（ABI/payload 契约与 ADR）→ `T-M2-02`（原 T-M1-15 最小诊断载荷实现），见第 6 节。
- **T-M1-16 前置胶水缺口**：`T-M1-16` 置 `blocked`；2026-12-30 用户在设备上线后确认派发，执行会完成主机侧镜像构建/校验但按停止条件未执行真机 boot，源码级确认两项必现阻塞：`boot_args`/ADT 落在 XNU bootstrap 映射之前 + `kernel.macho` 未按 Mach-O 段加载/flatten；修复任务 `T-M1-27`，验收后重新进入 `T-M1-16` RAM 冒烟。另：早期 root-mount 前日志出口与 host USB ECM 网络配置（无 sudo/CAP_NET_ADMIN）需在重试前确认。
- **真机胶水任务线与进度（2026-12-29）**：`T-M1-19` 已完成（`9f0d2d7`，实机 stock 为 boot header v0/无 AVB footer/独立 vbmeta hash descriptor、boot 分区 `0x8000000` 非 A/B）；`T-M1-20` 已验收（`ebe83c4`，`boot/pack` v0/v2 + board `[boot]`）；`T-M1-21` 已验收（`c5c06b4`，受控 RAM-only `ram-boot`，mock 测试，未执行真机）；`T-M1-22` 已验收（`57cfdae`，host 合成后端串接 platform/clock/CPU/UFS/USB 初始化序列）；主控已拆分真机胶水线：`T-M1-23` 已验收（`dae4ac0`，真机引导镜像布局与 ABL→引导链入口集成）→ `T-M1-24` 已验收（`f68e6b5`，kernel CI run `52438770108` 成功；仓库 2026-12-29 改公开后标准 runner 免费，历史 billing 阻塞解除）→ `T-M1-25` 已验收（`e6273b4`，kernel CI run `52456949721` 成功，UFS/HFS+ 只读挂载胶水）→ `T-M1-26` 已验收（`cb8d22f`，kernel CI run `52469188788` 成功，USB DWC3/CDC-ECM + UDP 5140 日志胶水）；四张真机胶水任务已全部验收；`T-M1-16` 2026-12-30 因 T-M1-27 阻塞未执行真机 boot；`T-M1-17`/`T-M1-18` 已验收（`2e4f63f`/`925070e`）。
- **DEVELOPMENT 内核配置**：M0 的 hello CI 使用 `RELEASE`（`DEVELOPMENT` 的 UBSan verifier 问题未解）；后续任务不得静默切换，若需要 `DEVELOPMENT` 必须单独任务/证据。
- **自研引导链风险**：`boot/stage0`/`uefi`/`darwin` 全部自研且无现成路径，按契约+host tests+freestanding 编译分层推进；真机只在 `T-M1-16` 做单变量 RAM 验证。
- **不做持久写入**：M1 Gate 全程只用 `fastboot boot`；任何写 `boot`/overlay/分区操作必须另行用户确认、有回退镜像与发布 manifest。

---

## 6. M2 总看板

> 阶段目标（ARCHITECTURE 第 10 节）：**M2 存储/显示/触控/I/O 基础**——UFS/HFS+ 读写与根卷挂载；PMIC 电量计/充电输入；display DSI/MDP + 上电/背光/亮度；touch GT9886 + 按键；`image/build_rootfs.py` 产出可启动 rootfs；最小 recovery 诊断载荷（原 `T-M1-15`）；CPU 合成下 SpringBoard/Settings；runtime overlay 最小集（容器权限/early job/工具）。
> **设备离线期间的执行边界（2026-12-29 主控约定）**：手机当前无法连接电脑，`T-M1-16` 保持 `todo`；先串行执行不依赖真机的 M2 主机侧任务（可移植核心、主机测试、CI 构建链接、工具/文档/构建链）。任何需要真机取证的硬件事实只可引用 pinned Linux/DTS/规格书/既有证据，未取证项登记 `docs/STATUS.md`，不得声称真机验证通过；真机验证统一留 `T-M2-16`（并等待 `T-M1-16` 与用户确认）。M1 Gate 未完成前不得宣称 M2 Gate 通过。
> 默认串行：一次只派一个执行会话；每个任务完成后主控检查 `git log`/`git diff`、验收命令与证据，再更新本看板状态。
> **Userland 工具链决策（T-M2-10，2026-12-30 用户选择方案 B）**：真实 arm64e/iOS Mach-O/dylib 构建采用 **macOS CI runner（`macos-15-intel`）Xcode iPhoneOS SDK** 构建，产物经 artifact 上传且校验/签名流程可复现；`T-M2-19` 落地 CI 构建环境与样例验证后解除 `T-M2-02`/`T-M2-11`/`T-M2-12` 的真实二进制构建前置。仍禁止来源不明预编译二进制；Apple SDK 仅用于 runner 构建、不提交仓库。

| ID | 任务 | 状态 | 依赖 | 主要交付 |
| --- | --- | --- | --- | --- |
| T-M2-01 | Recovery 诊断载荷 ABI、payload 契约与 ADR | done | T-M1-13, T-M1-14, T-M1-23（主机侧） | 目标 ABI/payload 格式/init 注入/网络与 SSH 构建链决策 ADR + 契约文档，解阻原 T-M1-15（已验收 `877f6a4`） |
| T-M2-02 | Recovery 最小诊断载荷构建（原 T-M1-15） | done | T-M2-01, T-M2-10, T-M2-19（方案 B 用户已选） | `image/recovery` 最小 init/Dropbear 2024.86 源码构建/network.conf/LaunchDaemon/公钥输入校验 + 确定性 USTAR tar/manifest + host tests + macOS CI `recovery.yml` artifact（已验收 `a8d7159`/`e586fd6`，CI run `52627729806` 成功）；真机验证留 T-M2-16 |
| T-M2-03 | `runtime/` overlay 引擎完整化（声明式构建 + 安装/校验/回滚事务） | done | T-M0-07 | 补齐 `service-policy`/`plist-edit`/`firmware-stage` kind；确定性 manifest/tar；install/verify/rollback 事务引擎（mock SSH）+ 测试（已验收 `5b15e97`） |
| T-M2-04 | `image/` rootfs 构建最小链路（IPSW→稀疏 HFS+ 根镜像） | done | T-M0-03, T-M0-04, ADR-0006 | `layout.py` 布局校验、`build_rootfs.py` 解包/组装/VM 或容器编排/dry-run/manifest + 主机测试（已验收 `c283778`；真实 Apple 载荷组装拆至 T-M2-18） |
| T-M2-05 | `storage`：UFS/HFS+ 读写与 flush/durability 内核胶水 | done | T-M1-25 | `sm8150_ufs` 写/flush/durability 核心 + HFS+ 读写挂载绑定 + host tests + kernel CI 已验证（已验收 `d95701d`）；真机证据留 T-M2-16 |
| T-M2-06 | `display` 可移植核心与板级事实 | done | T-M1-02, T-M1-11 | `drivers/protocol/display-panel` DSI DCS/时序/scanout 校验核心 + `board.toml [display]` 来源化事实 + host tests + CI 链接（已验收 `0e4f2a4`） |
| T-M2-07 | `touch` GT9886 可移植核心与板级事实 | done | T-M1-02, T-M1-10 | `drivers/protocol/touch-core`（版本块/事件帧/坐标/触摸点状态/784 B 配置校验）+ `board.toml` 来源化事实 + fixtures + host tests（已验收 `5a533e5`） |
| T-M2-08 | `platform` 电量计/充电（PM8150B SMB5 + FG gen4）可移植核心 | done | T-M1-10 | `drivers/soc/sm8150/charger-fg` SMB5 USBIN/ICL/充电策略与 FG gen4 读取核心 + `board.toml [power]` 来源化事实 + host tests（已验收 `39b1083`） |
| T-M2-09 | `cpu` 最小 cpufreq/DVFS（OSM 硬件 DVFS/OPP） | done | T-M1-12 | `soc/sm8150/cpu` 新增 OSM DVFS/OPP 核心与 `board.toml [cpu.dvfs]` 来源化 55 OPP/3 域事实 + host tests（已验收 `892eb09`） |
| T-M2-10 | Userland 构建工具链 pin 与宿主构建框架 | done | T-M0-02 | 工具链 pin/宿主构建框架/`tools/build userland`/fake 工具链测试（已验收 `9301123`）；真实 iPhoneOS SDK 工具链阻塞，待用户选方案（`userland/TOOLCHAIN.md`） |
| T-M2-11 | Userland 基础工具源码实现（fbsopen/sbswake/sweettouch/sweetreboot/sweetdhcp） | done | T-M2-10, T-M2-19 | `userland/tools/` 五工具源码 + `targets.toml`/entitlements + C/Python host tests + macOS CI `userland-tools` artifact（已验收 `edf9dc3`/`05d128b`，CI run `52610792708`/`52612190689` 成功） |
| T-M2-12 | Safari/WebContent 修复源码构建（wrapper + NoJIT dylib + 注入签名） | done | T-M2-10, T-M2-19 | `userland/safari/` wrapper/NoJIT dylib/sweetinject/entitlements + host tests + macOS CI `userland-safari` artifact（已验收 `6ac3546`/`c6d7ec1`，CI run `52616987733`/`52617674155` 成功） |
| T-M2-13 | `runtime/overlay.toml` 最小真实覆盖集（launchd 策略/时区/earlyfix/固件 staging） | done | T-M2-03 | 7 条 overlay（五 kind 全覆盖）+ earlyfix 脚本/plist + `service-policy disabled-map` 引擎扩展 + 构建/verify/幂等测试（已验收 `e9a76eb`） |
| T-M2-14 | XNU 根卷读写与用户态启动最小路径（launchd/firstboot/健康标记） | done | T-M2-04, T-M2-05, T-M2-18 | `/sbin/launchd` 入口契约 + `/chosen` boot 元数据 + XNU 补丁 0006 + earlyfix 健康标记 boot/kernel 字段 + host tests + kernel CI 通过（已验收 `1c88077`/`74d126a`）；真机证据留 T-M2-16 |
| T-M2-15 | `tools/device`/`tools/evidence`/`tools/build` 主机侧扩展（冒烟/覆盖层/截图/重启/release 骨架） | done | T-M1-04, T-M1-21 | `device overlay/shot/reboot/smoke`、`remote_agent.py`、`tools/evidence` 状态生成、`tools/release`/`build release --dry-run` + host tests（已验收 `0a721f7` + `4ea420b`） |
| T-M2-16 | M2 真机 RAM/持久验证与 Gate 证据 | todo | T-M2-01～15, T-M2-17, T-M1-16, 设备恢复 + 用户确认 | 真机单变量验证（主屏/锁屏、触控/按键、Settings、SSH/截图/摄像头、rootfs/回退演练）并归档证据；写闪存须用户明确确认 |
| T-M2-17 | USB ECM BSD `ue0` ifnet 桥与用户态网络路径（ADR-0009 独立前置） | done | T-M1-26 | `sm8150_usb_ifnet` 可移植核心 + XNU `ue0` ifnet/dlil 胶水，UDP 5140 sink 共存；host tests + kernel CI 通过（已验收 `728b73f`）；真机验证留 T-M2-16 |
| T-M2-18 | `image/` Apple IPSW rootfs 实际组装（DMG/APFS 提取、PAC 适配、HFS+ 载荷注入→可启动 rootfs） | done | T-M2-04, ADR-0006, T-M2-10（按需） | pinned QEMU VM 工具链 + AEA/APFS 提取、PAC 改写/ldid 重签、firstboot、HFS+ 载荷注入 + 真实 IPSW 构建产出 469G 稀疏镜像/manifest + host tests（已验收 `824d6f9`）；真机启动/AMFI 证据留 T-M2-16 |
| T-M2-19 | Userland 方案 B：macOS CI runner Xcode iPhoneOS SDK 构建环境与样例验证 | done | T-M2-10, 用户决策方案 B（2026-12-30） | `userland.yml` CI + Xcode SDK 构建框架 + arm64e 样例可执行/dylib + `ldid -Cadhoc` 签名/Mach-O 校验 + artifact（已验收 `a4a05e5`/`cfadcc2`，CI run `52605702062` 成功） |

### M2 Gate 追踪（ARCHITECTURE 第 10 节）

- [ ] USB ECM `ue0` ifnet/用户态网络路径（T-M2-17，ADR-0009 独立前置）
- [ ] UFS/HFS+ 读写与根卷挂载（T-M2-05 主机/CI/kernel CI 已通过，真机证据归 T-M2-16）
- [ ] PMIC 电量计/充电输入（T-M2-08，真机证据归 T-M2-16）
- [ ] display DSI/MDP + 上电/背光/亮度（T-M2-06，真机证据归 T-M2-16）
- [ ] touch GT9886 + 按键（T-M2-07，真机证据归 T-M2-16）
- [ ] `image/build_rootfs.py` 产出可启动 rootfs（T-M2-04 骨架 + T-M2-18 真实 IPSW 组装/`fsck.hfsplus -n` 已通过；真机挂载启动证据留 T-M2-14/T-M2-16）
- [ ] 最小 recovery 诊断载荷 init/网络/SSH（T-M1-15 → T-M2-01/02：主机/CI 载荷已验收，真机 overlay/SSH 验证留 T-M2-16）
- [ ] CPU 合成下 SpringBoard/Settings（T-M2-14 主机/CI 路径已验收；真机启动证据归 T-M2-16）
- [ ] runtime overlay 最小集（容器权限/early job/工具，T-M2-03/10/11/12/13）
- [ ] 普通重启进入主屏/锁屏、触控/按键可用、Settings 可打开、SSH/截图/摄像头证据归档、rootfs 校验通过、回退演练（T-M2-16，需用户确认）
- [ ] **前置**：M1 Gate（T-M1-16 RAM 冒烟）完成

---

## 7. M2 任务卡

### T-M2-01 — Recovery 诊断载荷 ABI、payload 契约与 ADR

- **状态**：done（验收 commit `877f6a4`；`./tools/check` 397 项全绿；ADR-0009、`boot/recovery/README.md`、`boot/common/include/raphael_recovery_payload.h`、`pins/tooling.toml [dropbear]`、`tests/test_recovery_contract.py` 9 项）
- **派发/执行约定**：仅主机侧，**不得**修改 `docs/TASKS.md` 状态；不得把旧仓代码/补丁/脚本/rootfs 覆盖/镜像作为输入；不得依赖真机。
- **依赖**：T-M1-13, T-M1-14, T-M1-23（主机侧证据与模块已验收）；设备离线不阻塞。
- **目标**：为原 `T-M1-15` 给出可执行、可测试的 recovery 诊断载荷目标 ABI、镜像/载荷格式、注入与启动路径、网络与 SSH 构建链约定，形成 ADR 与契约文档，消除当前 blocked 根因。
- **范围**：
  - 研读并引用仓库内已验收契约/模块（`boot/`、`drivers/soc/sm8150/ufs|usb`、`kernel/subsystems/storage|usb`、`docs/ARCHITECTURE.md` 6.2/8、`docs/adr/`）与 pinned XNU/工具链来源；对至少两个候选路径（如 XNU/Darwin 用户态最小载荷 vs 独立 Linux initramfs 等）逐项评估可行性、签名/entitlements、构建工具链、启动注入点、与自研引导链/ADT 兼容性、安全边界与工作量。
  - 产出 ADR（如 `docs/adr/0009-recovery-payload-abi.md`，编号按仓库现状）与必要的契约文档/头文件草案（可放 `boot/common/include/` 或 `boot/recovery/README.md`，不写实现代码），明确：目标 ABI 与二进制格式、payload 装载/交接路径、init/启动入口、USB ECM 网络配置（192.168.7.2/24、默认路由/DNS 最小配置）、日志/SSH 通道、公钥/私钥输入仅本机 gitignored 约定、sshd 上游来源/pin/许可/构建方式、失败与回退语义、未决项与验证分层。
  - 如证据表明当前无法在无新上游/工具链 pin 下决策，明确写出阻塞项与所需用户/后续任务决策，不臆造。
  - 同步更新 `docs/STATUS.md` 的 M1-15 阻塞记录/M2 进展（不改 `docs/TASKS.md`）；新增可测试的静态/契约校验（如测试校验 ADR 引用来源与契约一致性、禁止私有内容）如适用。
- **非目标**：不实现载荷构建代码/shell/sshd 集成（T-M2-02）；不改 `boot/` 已验收实现；不接触设备/不写闪存；不改变 M1 Gate 范围。
- **验收**：
  - `./tools/check` 全绿；新增/修改文档与契约经 `tools/check` 敏感内容/引用校验通过；无私有/旧仓内容入库。
  - ADR 列出选项比较、明确决策/推荐与所有来源（pinned 文件+行号或仓库路径）；契约足以让 T-M2-02 直接实现；`docs/STATUS.md` 已更新。
- **证据**：commit `877f6a4`；`./tools/check` 397 项全绿；ADR `docs/adr/0009-recovery-payload-abi.md`、契约 `boot/recovery/README.md` 与头文件 `boot/common/include/raphael_recovery_payload.h`；pinned Dropbear 2024.86（`pins/tooling.toml [dropbear]`）；未测/阻塞：Mach-O 用户态工具链（T-M2-10）、USB ECM `ue0` ifnet 桥（T-M2-17）、`raphael_recovery=1` boot-arg 登记、真机签名/SSH 验证（T-M2-16）。

### T-M2-02 — Recovery 最小诊断载荷构建（原 T-M1-15）

- **状态**：done（验收 commit `a8d7159` + 回填 `e586fd6`；`./tools/check` 697 项全绿；macOS CI `recovery.yml` run `52627729806` 成功；artifact `recovery-payload` 含真实 arm64e Mach-O `init`/`dropbear`（Dropbear 2024.86 pin 源码构建）经 `ldid -Cadhoc` 签名/Mach-O/entitlements 校验、双构建字节一致；`raphael_recovery` boot-arg 已登记仅在 `recovery.toml` 引用；真机 overlay 安装/SSH 验证留 T-M2-16）
- **依赖**：T-M2-01, T-M2-10, T-M2-19（方案 B macOS CI SDK 构建环境）
- **目标**：按 `T-M2-01` ADR/契约实现最小 recovery 诊断载荷的确定性构建与 manifest（init、USB ECM 网络 192.168.7.2/24、SSH server、日志通道），主机可测试，真机验证留 `T-M2-16`。
- **范围**：
  - 在 `image/`（或 ADR 指定目录）新增最小载荷构建：配置/脚本/源码与上游 sshd pin（如需新 pin 更新 `pins/*.toml` 并核验 commit/hash/许可/`Origin`；禁止来源不明预编译二进制/旧仓脚本）。
  - 用户公钥/身份仅从 gitignored 本机输入读取，不写仓库/日志；构建输出到 gitignored 产物目录，确定性 manifest（哈希/尺寸/配置摘要，不含私有值）。
  - host tests 覆盖构建确定性、配置/脚本校验、坏 pin/缺私钥失败、敏感内容扫描；不依赖私有输入/网络/真机。
- **非目标**：不构建完整 iOS base rootfs/launchd/SpringBoard（T-M2-04/T-M2-14）；不做 overlay 安装/回滚（T-M2-03）；不写手机闪存。
- **验收**：
  - `./tools/check` 全绿；host tests 通过；产物可重复且无私有文件/密钥入库；本机可构建时记录产物 sha256（产物不入库）；未测真机行为登记 STATUS；不改 `docs/TASKS.md`。
- **证据**：commit `a8d7159`（回填 `e586fd6`、中间修复 `3c5b049`/`cd7449e`/`d95678b`/`1633dff`）；`./tools/check` 697 项全绿（新增 `tests/test_recovery_payload.py` 13 项、`tests/test_recovery_ci.py` 1 项）；macOS CI `.github/workflows/recovery.yml` run `52627729806` 成功（`macos-15-intel`、Xcode 16.4/16F6、SDK `iphoneos18.5`、ldid `v2.1.5-procursus8 -Cadhoc`、arm64e）；Dropbear 2024.86 pin archive 源码构建（621 objects）+ 本地补丁 `0001-accept-noop-recovery-flags.patch`（`patches/ORIGIN.toml` 记录来源/许可/哈希）；artifact `recovery-payload`：`manifest.json` sha256 `75d20bd4…`、`raphael-recovery-0.1.0.tar` 358,400 B sha256 `e731bef7…`、`init` 53,168 B `9817616e…`、`dropbear` 293,024 B `6d125cf9…`、`network.conf` `11ecc8b2…`、plist `45ac1659…`；`raphael_recovery` 登记于 `kernel/subsystems/core-kernel/manifest.toml`（`debug-only`，default 1）仅由 `boards/profiles/recovery.toml` 引用（daily/debug 不引用）；`tools/fetch-inputs` 纳入 Dropbear archive pin；新增 `image/recovery/{README.md,build.py,include,src,tests,entitlements,patches}`、`tools/build recovery`、`recovery.yml`；证据 `调试记录/2026-12-30-tm2-02-recovery/`；未测/遗留：真机 overlay 安装/launchd/AMFI/`ue0` IPv4/路由/DNS/Dropbear 公钥 SSH 登录/root 家目录核对（T-M2-16）、`runtime/overlay.toml` recovery 条目尚未声明（作为 T-M2-16 前置小任务后续接入）、未提交私有输入/密钥/产物。

### T-M2-03 — `runtime/` overlay 引擎完整化（声明式构建 + 安装/校验/回滚事务）

- **状态**：done（验收 commit `5b15e97`；`./tools/check` 424 项全绿；新增 `tests/test_runtime_overlay.py` 15 项 + `tests/test_runtime_transaction.py` 12 项；`./tools/build drivers` 9 模块 17/17；空 overlay 双构建字节一致 manifest sha256 `c82f7363…`、runtime.tar sha256 `4dbc37fb…`）
- **依赖**：T-M0-07
- **目标**：把 M0 最小 runtime 骨架扩展为 `docs/ARCHITECTURE.md` 6.2 规定的完整声明式覆盖层引擎：构建确定性、覆盖后 manifest、设备侧事务化 install/verify/rollback（可 mock 主机测试）。
- **范围**：
  - 扩展 `runtime/overlay.toml` schema/`runtime/build.py`：实现 `service-policy`、`plist-edit`、`firmware-stage`（依据 `boards/raphael/firmware.toml`/本机 `firmware.lock.toml` 规则校验，不泄露配置值）等 kind；`file-replace` 补充签名/entitlements 校验（`ldid -Cadhoc` 必有/可选，按已有输入/工具能力与来源）、`source_refs` 等字段；目标唯一、路径穿越/未声明固件组/未知 kind 严格拒绝。
  - 构建确定性：固定 tar 元数据，双次构建字节一致；manifest 记录版本/输入哈希/条目/签名与权限信息，不包含私有值；支持真实条目与空清单。
  - 实现设备侧事务协议（可经注入 transport，默认不连接真机/不硬编码私有路径）：只读预检 → 写前备份 `/private/var/tmp/raphael-overlay-backup/<ver>/` → 临时文件 → `rm` 目标 → 写入 → 回读 sha256 校验 → 全成功写 `applied.json`；任一步失败按备份逆序自动回滚；`verify` 核对 sha256/mode/owner/symlink/固件哈希/launchd 服务状态，输出 `checked/errors/ok` JSON；`rollback` 按清单恢复并保留日志。
  - 新增/扩展主机测试（合成 fixture + 内存/临时目录 mock transport），覆盖每个 kind 正负例、事务失败各阶段回滚、确定性、注入/命令安全（不拼 shell、不落密钥）、缺输入失败；测试必须能失败（mutation/负例）。
  - 更新 `runtime/README.md`/`tools/build runtime` 帮助与 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`（如适用）；不改 `docs/TASKS.md`。
- **非目标**：不填充真实 overlay 内容条目（T-M2-13）；不执行真机 install/verify/rollback（留 T-M2-16）；不引入旧仓脚本/rootfs 覆盖。
- **验收**：
  - `./tools/check` 全绿；`tools/build runtime` 双构建字节一致；新增 host tests 覆盖构建/安装/校验/回滚与全部失败路径；无私有内容入库。
- **证据**：commit `5b15e97`；`./tools/check` 424 项全绿；`runtime/build.py`（五 kind、Mach-O `ldid -Cadhoc`/entitlements 校验、确定性 manifest/payload/tar）、`runtime/transaction.py`（可注入 transport、备份/临时/rm/回读/`applied.json`/失败逆序回滚、verify JSON、rollback）、`boards/raphael/firmware.toml` 公开组规则、`runtime/README.md`、合成固件/故障注入/mutation 测试；未测/遗留：真实 overlay 内容（T-M2-13）、真机 SSH transport 与 launchd 服务状态（T-M2-16）、真实 ldid 对真实 Mach-O 的签名仅 synthetic fixture、同版本重复安装按预检拒绝。

### T-M2-04 — `image/` rootfs 构建最小链路（IPSW→稀疏 HFS+ 根镜像）

- **状态**：done（验收 commit `c283778`；`./tools/check` 447 项全绿、新增 `tests/test_image_rootfs.py` 23 项；`tools/build rootfs --check-layout` 通过；真实私有 IPSW `--dry-run` 通过且未写文件；本任务只交付布局/校验/容器编排/dry-run/manifest 骨架，**真实 Apple rootfs 组装未实现**（helper 在未实现组装前 exit 4 明确拒绝），拆分为 `T-M2-18`）
- **依赖**：T-M0-03, T-M0-04, ADR-0006
- **目标**：实现 rootfs 底包构建的主机可测最小链路：按 `board.toml` 分区/大小约束布局，IPSW→rootfs 基础镜像 + manifest；构建在一次性 Linux VM/容器内完成（ADR-0006），宿主不依赖 sudo/loop。
- **范围**：
  - 新增 `image/` 下 `layout.py`（分区/几何/稀疏 HFS+ 布局计算与校验，消费 `board.toml [storage]` 及后续来源化事实，不复制常量）与 `build_rootfs.py`（IPSW 输入路径/指纹校验、解包/组装编排、VM/容器驱动接口、`--dry-run`、manifest：IPSW 指纹/大小/布局/输入哈希/工具版本/输出 sha256；产物仅 gitignored `artifacts/`/私有路径，不进仓库）。
  - 明确并文档化当前工具链能力（本机/CI Ubuntu runner 的 Docker/KVM/qemu/mkfs/fsck.hfsplus 等）与不可用时的明确失败；不虚构 Apple 私有格式支持，不复制 Apple 私有文件入仓。
  - 主机测试（合成 fixture，不依赖私有输入/网络）：布局计算、非法几何/分区/大小失败、manifest 校验、缓存/确定性、VM/容器封装调用命令构造与错误传播；如本机可用，可做一次真实 IPSW rootfs 构建 smoke 并归档脱敏证据（大产物不入库）；测试必须能失败。
  - 新增 `tools/build rootfs` 子命令（dry-run/smoke 可用）与 CI `host.yml` 可运行部分；更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`；不改 `docs/TASKS.md`。
- **非目标**：不实现运行时 overlay（T-M2-03/13）；不实现用户态启动/launchd（T-M2-14）；不向手机写入/刷机；不提交 IPSW/rootfs 镜像。
- **验收**：
  - `./tools/check` 全绿；host tests 通过且负例能失败；`tools/build rootfs --dry-run` 可运行；若本机完成 smoke，记录产物哈希/大小/manifest 证据路径且不入库；无私有内容入库。
- **证据**：commit `c283778`；`./tools/check` 447 项全绿；`./tools/build rootfs --check-layout` real board layout OK；真实私有 IPSW `--dry-run` 通过（大小/SHA256/ZIP/布局/Docker/宿主机 `fsck.hfsplus` 校验，未写文件）；合成 ZIP 容器 smoke 因默认 `ubuntu:24.04` 缺 `unzip` 按预期失败；证据目录 `调试记录/2026-12-29-tm2-04-rootfs/`；未测/遗留：Apple DMG/APFS 提取、arm64e PAC 适配、HFS+ 载荷注入（→ T-M2-18）、含 `unzip`/`hfsprogs` 的受控容器镜像、完整 8.68 GB IPSW 构建、真实 468 GiB 稀疏镜像 `fsck.hfsplus` 耗时、`rootfs.yml` 接入。

### T-M2-05 — `storage`：UFS/HFS+ 读写与 flush/durability 内核胶水

- **状态**：done（验收 commit `d95701d`，CI 记录 `db9e91a`；`./tools/check` 588 项全绿、`./tools/build drivers` 12 模块 22/22；`tools/xnu-tree verify` 6 patches tree `a3b78563…`；kernel CI run `52527016793` 成功、host CI `52527016764` 成功；真机 UFS/HFS+ 读写/flush 证据留 T-M2-16）
- **依赖**：T-M1-25
- **目标**：在既有只读 UFS/HFS+ 基础上实现可移植读写/flush/durability 核心与 XNU 只读之外的读写挂载绑定（写入范围仅 `userdata` 根分区白名单），host 可测、kernel CI 可链接，真机验证留 `T-M2-16`。
- **范围**：
  - 在 `drivers/soc/sm8150/ufs` 保持已验收只读 API 不回归的前提下增加写/trim 禁止或白名单写/flush/durability 可移植核心（`WRITE(10)`/缓存 flush/错误传播/只读锁升级为显式写解锁仅对 root 分区与来源化白名单），新增来源需写入 `board.toml` 或 pinned Linux/XNU 引用（不臆造寄存器/时序）。
  - 在 XNU 侧把内置 Apple OSS HFS+ 从只读绑定扩展为读写挂载（或最小可写路径）并提供 flush/durability hook；所有树内改动经 `tools/xnu-tree` 提交式补丁 + `.license`/`series`/verify；不改写 HFS+ 语义。
  - 新增/扩展 host 合成后端测试与 mutation（写入边界/只读分区拒绝/跨分区拒绝/flush 失败传播/durability 顺序/挂载失败回滚），kernel CI 成功且 manifest 含新 marker/补丁；更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`/`kernel/subsystems/storage/manifest.toml`/模块 README。
- **非目标**：不做 journal/文件系统修复/写任意外部 GPT 分区；不做 rootfs 构建（T-M2-04）；不做用户态启动（T-M2-14）；不接触真机/不写闪存。
- **验收**：
  - `./tools/check` 全绿、`./tools/build drivers` 通过、`tools/xnu-tree verify` 可复现、kernel CI 成功且 manifest 校验通过；新增 host/mutation 测试能失败；来源完整、无私有内容；不改 `docs/TASKS.md`。
- **证据**：commit `d95701d`（CI 记录 `db9e91a`）；`./tools/check` 588 项全绿；`./tools/build drivers` 12 模块 22/22；`tools/xnu-tree verify` 6 patches tree `a3b785632688983bf4ea85db79062cb61630d290`；kernel CI run `52527016793` 成功（`kernel.macho` 13,989,696 B sha256 `f679a357…`、`kernel-manifest.json` validate OK、`sm8150_ufs` 4 源对象、新旧 marker 命中、6 patches `e7b0bde2…`）；host CI `52527016764` 成功；新增 `drivers/soc/sm8150/ufs` 写/flush/durability 核心（`WRITE(10)`/`SYNCHRONIZE CACHE(10)`、root 白名单写、边界/对齐/错误传播）、XNU 补丁 `core/0005-enable-read-write-hfs-root-with-flush-durability.patch`、`board.toml` `write_whitelist`/`[ufs]` 来源化字段、`pins/{linux-reference,xnu}.toml` 更新、扩展 host/mutation 测试；证据 `../调试记录/2026-12-29-tm2-05-storage/`；未测/遗留：真机 UFS 写/flush/HFS+ 读写挂载/flush/durability 证据（T-M2-16）、journal/fsck/trim UNMAP/外部 GPT 写/rootfs 构建/用户态启动。

### T-M2-06 — `display` 可移植核心与板级事实

- **状态**：done（验收 commit `0e4f2a4`；`./tools/check` 471 项全绿、`./tools/build drivers` 10 模块 18/18；新增 `drivers/protocol/display-panel` 与 `tests/test_display_panel.py` 23 项含 10 个 mutation；`kernel/subsystems/display/manifest.toml` 新建；未实现真机 DSI/MDP/背光胶水，留后续/真机取证）
- **依赖**：T-M1-02, T-M1-11
- **目标**：为 M2 display 阶段落可主机测试的 DSI/MDP/面板数据驱动核心与来源化板级事实；内核胶水可留后续或按既有模块模式提供薄接口，所有未取证硬件数字明确登记，不臆造。
- **范围**：
  - `drivers/protocol/`（如 `display-panel` 或按架构命名）或 `drivers/board/raphael/panel` 可移植 C11 模块：面板初始化/上电/断电/亮度 DCS 0x51/睡眠 0x11/0x29/0x28/0x10 命令序列数据模型与校验、时序/延迟校验、scanout 配置（分辨率/格式/行对齐/刷新模式）校验；纯逻辑、无 MMIO/libc/锁。
  - 按 pinned mainline panel/DSI/MDP 来源与现有 `board.toml [display]` 补全/来源化 M2 所需事实（面板 ID/时序/命令负载若未取证则保留待取证，不硬填）；同步 pins 校验与 `tools/check` schema。
  - `module.json` + host tests + mutation（错误命令/长度/时序/分辨率/亮度上限必须被拒），纳入 `boards/raphael/modules.toml`、`kernel/subsystems/display/manifest.toml`（新建）与 kernel CI（不要求真机点亮）；文档 `README`、`docs/STATUS.md`/`SUBSYSTEMS.md`；不改 `docs/TASKS.md`。
- **非目标**：不实现真机 DSI/MDP MMIO 内核胶水/背光驱动（可由后续胶水任务）；不依赖真机；不改 GPU。
- **验收**：
  - `./tools/check` 全绿、`./tools/build drivers` 通过、kernel CI 成功且 manifest 含新模块/测试；来源完整、无私有内容；新增测试能失败。
- **证据**：commit `0e4f2a4`；`./tools/check` 471 项全绿；`./tools/build drivers` 10 模块 18/18（`protocol/display-panel:display_panel_host`）；新增 `drivers/protocol/display-panel/*`（纯 C11，DCS 0x51/0x11/0x29/0x28/0x10 序列/亮度/时序/scanout 1080x2340 XRGB8888/RGB888/32-pixel 对齐/TE 校验）、`board.toml [display]` 来源化字段、`pins/linux-reference.toml` 12 条核验路径、`tests/test_display_panel.py` 23 项含 10 个 C mutation、显示 manifest/模块接线/文档；未测/遗留：DSI/MDP MMIO、时钟/PHY/供电、GPIO reset/TE、背光与 XNU IOKit 胶水、装机面板 ID/完整 on-off 命令负载/亮度 remap/ESD 真机取证（后续/T-M2-16）；kernel CI run `52490833577` 成功（host CI `52490833590`/`52492385160` 成功）。

### T-M2-07 — `touch` GT9886 可移植核心与板级事实

- **状态**：done（验收 commit `5a533e5`；`./tools/check` 504 项全绿、`./tools/build drivers` 11 模块 19/19；新增 33 项测试含 14 个 C mutation；`kernel/subsystems/touch/manifest.toml` 新建；`xnu-tree verify` 5 patches 未回归；未实现 I2C/HID/IRQ/固件下载真机胶水，留后续/T-M2-16）
- **依赖**：T-M1-02, T-M1-10
- **目标**：实现 GT9886 协议/配置解析的可移植核心（`drivers/protocol/touch-core`）、来源化板级事实与测试夹具，为 M2 触控胶水提供稳定逻辑层。
- **范围**：
  - 按 pinned Linux goodix（GT9886/`goodix,gt9889`）驱动与 `board.toml [touch]` 来源实现：版本块/配置块解析（含 784 B 配置校验/校验和规则按驱动来源）、触摸事件帧（状态/坐标/触摸点/按键映射）、坐标缩放/边界校验；纯逻辑无 I2C/MMIO。
  - 补全 `board.toml [touch]` 缺失的引脚/I2C/时钟/复位/中断时序事实（仅 pinned 来源，未知登记待取证）；同步 `pins/linux-reference.toml` 路径校验与 `tools/check`。
  - `module.json`、合成帧/配置 fixtures（不含私有固件内容）、host tests + mutation（坐标越界/坏长度/坏校验/错误触摸点必须拒绝）；纳入 `boards/raphael/modules.toml`、`kernel/subsystems/touch/manifest.toml`（新建）与 kernel CI；更新文档，不改 `docs/TASKS.md`。
- **非目标**：不实现 I2C/HID 硬件胶水（后续）；不提交私有 GT9886 配置固件文件；不接触设备。
- **验收**：
  - `./tools/check`、`./tools/build drivers`、kernel CI 成功；来源与待取证项完整；测试能失败；无私有内容入库。
- **证据**：commit `5a533e5`；`./tools/check` 504 项全绿；`./tools/build drivers` 11 模块 19/19（`protocol/touch-core:touch_core_host`）；`tests/test_touch_core.py` 30 项含 14 个 C 源 mutation；新增 `drivers/protocol/touch-core/*`（纯 C11：cfg-bin/784 B normandy 配置校验、版本块、GT9886 事件帧/触摸点/坐标缩放/按键映射）、`board.toml [touch]` 来源化 I2C/IRQ/复位/pinctrl/limit 等事实、`pins/linux-reference.toml` 新增核验路径、touch manifest/模块接线/文档；未测/遗留：GENI I2C/GPIO/regulator/IRQ/私有 cfg+fw 下载命令/ESD/doze 与 XNU input 胶水、私有固件加载校验、真实 sensor id/方向/时序/手感待后续与 T-M2-16；kernel CI run `52495603116` 成功（host CI `52495603167` 成功）。

### T-M2-08 — `platform` 电量计/充电（PM8150B SMB5 + FG gen4）可移植核心

- **状态**：done（验收 commit `39b1083`；`./tools/check` 534 项全绿、`./tools/build drivers` 12 模块 20/20；新增 `drivers/soc/sm8150/charger-fg` 与 `tests/test_charger_fg.py` 24 项含 12 个 mutation；`xnu-tree verify` 5 patches 未回归；无真机 PMIC/FG 胶水，留后续/T-M2-16）
- **依赖**：T-M1-10
- **目标**：为 M2 充电输入/电量计实现有来源的可移植核心与板级事实，不臆造充电曲线/未取证阈值；为后续真机胶水提供接口。
- **范围**：
  - 扩展 `drivers/soc/sm8150/platform`（或新增子模块，保持已验收接口不回归）：SMB5 USBIN/ICL/充电状态读取/最小策略、FG gen4 读取与单位换算（按 pinned mainline/DTS/规格书来源）；纯逻辑、寄存器/位域全部来自 `board.toml [power]` 并逐项来源。
  - 补全 `board.toml [power]` 所需电量计/充电字段（仅已核验来源；充电曲线/温控阈值等未取证项不硬填），`tools/check` schema/来源校验。
  - host tests + mutation（错误寄存器/位域/边界/未授权写拒绝/错误传播），kernel CI 通过；更新 `kernel/subsystems/platform/manifest.toml`、`docs/STATUS.md`/`SUBSYSTEMS.md`、模块 README；不改 `docs/TASKS.md`。
- **非目标**：不做完整充电策略/温控/待机（M4）；不实现真机 PMIC 胶水（后续）；不接触设备。
- **验收**：
  - `./tools/check`、`./tools/build drivers`、kernel CI 成功；来源完整；host/mutation 测试能失败。
- **证据**：commit `39b1083`；`./tools/check` 534 项全绿；`./tools/build drivers` 12 模块 20/20（`soc/sm8150/charger-fg:sm8150_charger_fg_host`）；`tests/test_charger_fg.py` 24 项含 12 个 C/facts mutation；本地 aarch64-none-elf `sm8150_charger_fg.o` 编译/符号/marker 命中；`board.toml [power]` 新增 87 个来源化 SMB5/FG 字段、`pins/linux-reference.toml` 新增 8 条 raphael-dts 核验路径、platform manifest/文档；未测/遗留：真机 SPMI/VADC/IMA/FG SRAM/IRQ 胶水、真机寄存器/APSD/ICL/FG 换算取证、充电曲线/JEITA/温控/step charging/profile/校准/QNOVO/ESR/SOH/Xiaomi report_full 平滑/PM8150B v1-v2 SRAM 差异（留后续/T-M2-16）；kernel CI run `52501381217` 成功（host CI `52501381340` 成功）。

### T-M2-09 — `cpu` 最小 cpufreq/DVFS（OSM 硬件 DVFS/OPP）

- **状态**：done（验收 commit `892eb09`；`./tools/check` 564 项全绿、`./tools/build drivers` 12 模块 21/21；新增 `tests/test_cpu_dvfs.py` 30 项含 18 个 mutation；原 PSCI/拓扑 API 未回归；`xnu-tree verify` 5 patches 未回归；无真机 MMIO/时钟框架胶水，留后续/T-M2-16）
- **依赖**：T-M1-12
- **目标**：补齐 M1 遗留的最小 cpufreq/DVFS 可移植核心：按 pinned Linux `qcom,cpufreq-hw`/OSM/DTS 来源实现频域/OPP/硬件 DVFS 寄存器映射与频率切换校验，不硬填频率表；host 可测、CI 可链接。
- **范围**：
  - 来源核验（pinned `linux-reference` 新增/核验 cpufreq-hw/OSM 相关文件与 dtsi 行号；所有数字写入 `board.toml [cpu]` 带来源，若 DTS/pinned 无法确认则登记待取证不臆造）。
  - 在 `drivers/soc/sm8150/cpu` 扩展（保持既有 PSCI/拓扑 API 不回归）：频域/OPP 表解析/选频、硬件 DVFS 寄存器读写封装/错误传播/无效频率拒绝；不实现 thermal/governor 策略。
  - host tests + mutation（频率越界/表项错误/寄存器错误传播/域映射错误必须失败），纳入 manifest/CI/README；更新 `docs/STATUS.md`/`SUBSYSTEMS.md`；不改 `docs/TASKS.md`。
- **非目标**：不做 thermal/能效/governor/真机频率验证；不改已验收 PSCI API；不接触设备。
- **验收**：
  - `./tools/check`、`./tools/build drivers`、kernel CI 成功；来源与待取证项完整；测试能失败。
- **证据**：commit `892eb09`；`./tools/check` 564 项全绿；`./tools/build drivers` 12 模块 21/21（`soc/sm8150/cpu:sm8150_cpu_dvfs_host`）；`tests/test_cpu_dvfs.py` 30 项含 18 个 mutation；`board.toml [cpu.dvfs]` 24 标量/3 频域/55 OPP 来源化事实，`pins/linux-reference.toml` 新增/核验 `qcom-cpufreq-hw.c` 等 4 路径；本地 aarch64-none-elf `sm8150_cpu_dvfs.o` 编译/符号/marker 命中；未测/遗留：真机 MMIO/时钟框架胶水、真实硬件 LUT/boost 行、逐 OPP 电压（DTS 无 `opp-microvolt`）、GPLL0 alternate rate、per-core DCVS 状态、thermal/governor/LMH/OSM-L3 互连/RPMh 投票（后续/T-M2-16）；kernel CI run `52506338890` 成功（host CI `52506338796` 成功）。

### T-M2-10 — Userland 构建工具链 pin 与宿主构建框架

- **状态**：done（验收 commit `9301123`；`./tools/check` 580 项全绿；`tools/build userland --check` 按预期因缺本地 SDK/工具链失败且不产半成品；pin LLVM 19.1.0 源码/ldid 核验；**真实 iPhoneOS SDK/`libSystem.tbd` 工具链阻塞**，详见 `userland/TOOLCHAIN.md` 方案 A 本地 gitignored SDK / B macOS CI SDK / C 保持阻塞，待用户决策）
- **依赖**：T-M0-02
- **目标**：为 M2 用户态工具/dylib 建立可复现、可溯源的构建工具链与宿主构建框架（不依赖来源不明预编译二进制，不复制旧仓产物）。
- **范围**：
  - 调查并固定构建所需工具链/头文件/链接器/签名链（如 Apple 开源头文件/开源 clang/ld64/lld/ldid 等可用来源；SDK/框架头等私有输入仅本机 gitignored 约定，或给出合规替代/阻塞报告）；更新 `pins/tooling.toml`/`pins/*.toml` 并核验 URL/commit/hash/许可/`Origin`。
  - 新增 `userland/` 构建框架（如 Makefile/脚本/统一 `tools/build userland` 或子命令骨架）：确定性输出到 gitignored `artifacts/`，`ldid -Cadhoc` 与 entitlements 流程可测试（mock/合成输入），不需要真机。
  - host tests 覆盖 pin 完整性、缺工具链/缺输入明确失败、构建封装参数/确定性/签名步骤；文档 `docs/STATUS.md` 记录已固定/阻塞项；不改 `docs/TASKS.md`。
- **非目标**：不实现具体工具/Safari 修复（T-M2-11/12）；不提交 Apple 私有 SDK/头文件；不接触设备。
- **验收**：
  - `./tools/check` 全绿；host tests 通过；所有新来源经核验并记录；如无法获取合规工具链则明确阻塞证据与后续选项，不假装构建通过。
- **证据**：commit `9301123`；`./tools/check` 580 项全绿；`userland/build_framework.py`（显式工具链/SDK 配置、确定性 clang/ld64.lld 构建、`ldid -Cadhoc` 签名与 Mach-O/`LC_CODE_SIGNATURE` 校验、manifest、原子输出）、`tools/build userland`、`userland/README.md`、`userland/TOOLCHAIN.md`（阻塞报告与 A/B/C 方案）、`pins/tooling.toml [userland_toolchain]`、`pins/gpu-userland.toml` LLVM 19.1.0 源码 pin 核验、`tests/test_userland_toolchain.py` 14 项 + `tests/test_pins.py` 扩展；未测/遗留：真实 arm64e/iOS Mach-O/dylib/Dropbear 构建被 iPhoneOS SDK/libSystem.tbd/框架 stub 阻塞（需用户决策）、AMFI/entitlements/PAC 真机验证留 T-M2-16、未实现 T-M2-02/11/12 具体源码；kernel CI run `52511065412` 成功（host CI `52511065439` 成功）。

### T-M2-11 — Userland 基础工具源码实现（fbsopen/sbswake/sweettouch/sweetreboot/sweetdhcp）

- **状态**：done（验收 commit `edf9dc3` + 回填 `05d128b`；`./tools/check` 675 项全绿、`./tools/build drivers` 12 模块 22/22、C `tools_host` 180 checks；macOS CI `userland` run `52610792708`/`52612190689` 成功，五个 arm64e Mach-O + entitlements + `ldid -Cadhoc` 校验通过、双构建一致；真机运行留 T-M2-16）
- **依赖**：T-M2-10, T-M2-19（方案 B macOS CI SDK 构建环境）
- **目标**：以新仓干净重写方式实现 M2/M3 所需基础用户态工具源码与可复现构建/签名；行为契约来源写清，不复制旧仓代码/二进制。
- **范围**：
  - `userland/tools/` 下实现最小工具集（按新证据/契约确定每个工具目标与 Apple/内核接口：`fbsopen`、`sbswake`、`sweettouch`、`sweetreboot`、`sweetdhcp` 或按架构命名；若某工具依赖未取证私有 API 则先写契约/证据并拆分，不臆造）。
  - 工具源码/头/README/构建脚本/entitlements/`ldid -Cadhoc` 流程；所有输入/输出与错误语义可 host 测试（mock syscall/ABI）；不把密钥/私有路径写入代码；输出仅 gitignored 产物。
  - host tests 覆盖参数校验/错误路径/协议编码（touch 事件、DHCP 报文、reboot 类型映射等可纯逻辑部分）+ mutation 必须失败；更新 `docs/STATUS.md`/`SUBSYSTEMS.md`；不改 `docs/TASKS.md`。
- **非目标**：不在真机安装/运行（留 T-M2-13/16）；不实现 Safari 修复（T-M2-12）；不复制旧仓脚本/二进制。
- **验收**：
  - `./tools/check` 全绿、构建成功且双次产物字节一致/签名校验通过（在工具链可得时）；无私有内容入库。
- **证据**：commit `edf9dc3`（回填 `05d128b`）；`./tools/check` 675 项全绿；`./tools/build drivers` 12 模块 22/22；`userland/tools/{common,fbsopen,sbswake,sweettouch,sweetreboot,sweetdhcp}`、`userland/tools/entitlements/*.plist`、`userland/targets.toml`、`userland/tools/README.md`、`userland/tools/tests/{test_tools.c,run_tests.sh}`、`tests/test_userland_tools.py` 6 项；macOS CI `userland` run `52610792708`（`edf9dc3`）/`52612190689`（`05d128b`）成功、host 同步成功；artifact `userland-tools` 五工具 arm64e Mach-O + manifest，`LC_CODE_SIGNATURE` flags `0x2`/entitlements 校验通过、run1/run2 字节一致；sha256：fbsopen `c6ec5e05…`、sbswake `32e8657d…`、sweettouch `da65dc77…`、sweetreboot `bcfb6f77…`、sweetdhcp `1239796b…`、manifest `bf7a57bf…`；证据 `调试记录/2026-12-30-tm2-11-userland-tools/`；未测/遗留：五工具未在真机运行、FBS/SBS/IOHID/IPConfiguration 私有接口/entitlements/AMFI 在新 rootfs/kernel 行为待 T-M2-16、`sweettouch` 合成 HID 依赖 event responder、`sweetreboot` 依赖的 `kern.sweet_reboot_mode` sysctl 新内核尚未暴露（当前明确失败不重启）、未加入 `runtime/overlay.toml`/overlay 安装留后续/T-M2-16。

### T-M2-12 — Safari/WebContent 修复源码构建（wrapper + NoJIT dylib + 注入签名）

- **状态**：done（验收 commit `6ac3546` + 回填 `c6d7ec1`；`./tools/check` 683 项全绿、`./tools/build drivers` 12 模块 22/22；macOS CI `userland` run `52616987733`/`52617674155` 成功；artifact `userland-safari`：MobileSafari.wrapper / libSweetNoJIT.dylib / sweetinject 均 arm64e PAC00、`ldid -Cadhoc` flags `0x2`/entitlements 校验通过、双构建一致；真机替换/AMFI 行为留 T-M2-16）
- **依赖**：T-M2-10, T-M2-19（方案 B macOS CI SDK 构建环境）
- **目标**：以新仓源码重建并确定性构建 Safari 容器 URL wrapper、WebContent NoJIT dylib 与注入/签名工具链，纳入后续 overlay；不复制旧仓二进制/脚本。
- **范围**：
  - 按根因与证据（如容器 URL 缺失导致 nil；无 PAC JIT `retab` SIGILL；execve 改变 audit token 不可用等旧仓结论仅作待复核线索，需新证据/机制说明）编写清理后的最小源码、entitlements、注入工具与构建代码，输出确定性产物/签名校验 manifest。
  - 支持宿主模拟/静态测试（Mach-O 注入/LC_LOAD_DYLIB 构造、entitlements 解析、`ldid -Cadhoc` 标志、签名验证等可测部分）；不包含 Apple 原版二进制；产物仅 gitignored。
  - host tests + mutation（漏注入/错签名/未设 JIT=0/错误 entitlements 必须被拒）；更新 `docs/STATUS.md`/`SUBSYSTEMS.md`；不改 `docs/TASKS.md`。
- **非目标**：不在真机替换系统文件（归 T-M2-13/16 且需用户确认）；不引入来源不明预编译 dylib。
- **验收**：
  - `./tools/check` 全绿；host tests 通过；构建确定性/签名校验按工具链可用性验证并记录；无私有内容入库。
- **证据**：commit `6ac3546`（回填 `c6d7ec1`）；`./tools/check` 683 项全绿；`./tools/build drivers` 12 模块 22/22；macOS CI `userland` run `52616987733`/`52617674155` 成功、host 同步成功；artifact `userland-safari`：`bin/MobileSafari.wrapper` 52,272 B sha256 `f11bd1a1…`（identifier `com.apple.mobilesafari`/entitlements 通过）、`lib/libSweetNoJIT.dylib` 50,160 B sha256 `e209b1c5…`（无多余 entitlements）、`bin/sweetinject` 52,720 B sha256 `7dd88406…`、`manifest.json` sha256 `bc32774f…`，`--verify` 8 targets OK、双构建字节一致；新增 `userland/safari/{README.md,wrapper,nojit,inject,entitlements,tests}/`、`tests/test_userland_safari.py`、`userland/targets.toml`/`build_framework.py`/`userland.yml` 扩展；证据 `调试记录/2026-12-30-tm2-12-userland-safari/`；未测/遗留：真机替换/AMFI/运行行为与原始 MobileSafari/WebContent entitlements 重签验证留 T-M2-16、`JSC_useJIT`/`JavaScriptCoreUseJIT` 的 JSC 源码 pin 未记录、未修改 `runtime/overlay.toml`。

### T-M2-13 — `runtime/overlay.toml` 最小真实覆盖集（launchd 策略/时区/earlyfix/固件 staging）

- **状态**：done（验收 commit `e9a76eb`；`./tools/check` 595 项全绿、`./tools/build drivers` 12 模块 22/22；runtime 双构建字节一致 manifest sha256 `d08fd8b1…`/tar `a73669d3…`；7 条真实 overlay、五 kind 覆盖、`service-policy layout="disabled-map"`；未执行真机 install/verify/rollback）
- **依赖**：T-M2-03
- **目标**：按 `docs/ARCHITECTURE.md` 6.2 初始清单落地声明式 overlay 最小集与其源码（不依赖旧仓内容），经 T-M2-03 引擎确定性构建/verify。
- **范围**：
  - `runtime/overlay.toml` 与 `runtime/src/` 完整声明（至少：launchd 服务 enable/disable 的 `service-policy`/`plist-edit` 策略、时区 `symlink`、`file-replace` earlyfix 脚本（rowalign/容器权限修复/健康标记，幂等轻量，不常驻大进程）、固件 `firmware-stage` 分组规则引用 `boards/raphael/firmware.toml`（不写私有路径/值）等；具体集合按已有证据与架构 6.2，不臆造服务清单/plist key）。
  - earlyfix/辅助脚本可主机模拟测试：幂等、权限修复、错误路径、日志轻量；`tools/build runtime` 双构建一致并能通过 verify（mock 传输）；覆盖层条目目标唯一、不写仓库外路径、不泄漏私有值。
  - 更新 `runtime/README.md`、`docs/STATUS.md`/`SUBSYSTEMS.md`；不改 `docs/TASKS.md`。
- **非目标**：不执行真机安装/verify/rollback（T-M2-16，需确认）；不包含来源不明二进制；不改用户态工具源码（T-M2-11/12）。
- **验收**：
  - `./tools/check` 全绿、`tools/build runtime` 双构建字节一致、新增 host tests 通过且负例能失败；无私有内容入库。
- **证据**：commit `e9a76eb`；`./tools/check` 595 项全绿；`./tools/build drivers` 12 模块 22/22；`runtime/overlay.toml` 7 条（earlyfix script/LaunchDaemon、launchd disabled-map 10 个有证据禁用服务、launchd 缓存 plist-edit、wifid plist-edit、Asia/Shanghai symlink、firmware groups wifi/bt/adsp/gpu）、`runtime/src/earlyfix.sh`（rowalign=2、容器 nobody:000→501:501 修复、有界日志、健康标记）、`runtime/build.py`/`transaction.py` 扩展 `disabled-map`、`tests/test_runtime_overlay_real.py` 7 项；双构建 manifest sha256 `d08fd8b1…`、tar `a73669d3…`；未测/遗留：真机 install/verify/rollback（T-M2-16）、真实 Apple rootfs 上 plist 键存在性/语义、earlyfix 在 iOS 18 用户态工具可用性与 launchd 缓存生效、BTServer 偏好 plist、`private_nv` 组 staging、健康标记 boot/kernel 元数据（T-M2-14）。

### T-M2-14 — XNU 根卷读写与用户态启动最小路径（launchd/firstboot/健康标记）

- **状态**：done（验收 commit `1c88077` + 回填 `74d126a`；`./tools/check` 660 项全绿、`./tools/build drivers` 12 模块 22/22；`tools/xnu-tree verify` 7 patches tree `130a987c…`；kernel CI run `52568190980` 成功/host CI `52568191056` 成功，`kernel.macho` 14,006,248 B sha256 `a310bfd2…`；真机启动/AMFI/earlyfix 证据留 T-M2-16）
- **依赖**：T-M2-04, T-M2-05, T-M2-18
- **目标**：在 host/CI 层验证 XNU 从 `userdata` 读写挂载到最小用户态启动路径的衔接：root 挂载后启动 `/sbin/launchd`（或经证据确认的入口）与 firstboot/健康标记逻辑；真机行为留 `T-M2-16`。
- **范围**：
  - 在 XNU 树外/树内按最小机制实现根卷读写挂载、用户态入口启动（基于 pinned XNU/Darwin 源码证据；任何树内改动经 `tools/xnu-tree` 导出/verify/license），以及 `image/firstboot/` 或 runtime earlyfix 的健康标记/首次启动目录初始化最小逻辑；不新增未登记 boot-arg。
  - 与 T-M2-04 rootfs manifest/布局契约、T-M2-03/13 overlay 契约对齐；host 合成测试覆盖启动顺序、挂载失败/用户态缺失/健康标记失败等错误路径与 mutation；kernel CI 成功并含新补丁/marker。
  - 更新 `docs/STATUS.md`/`SUBSYSTEMS.md`/相关 manifest/README；不改 `docs/TASKS.md`。
- **非目标**：不实现 SpringBoard/图形合成/UI（后续）；不实现 GPU；不接触设备/不写闪存。
- **验收**：
  - `./tools/check`、`tools/xnu-tree verify`、kernel CI 成功；host/mutation 测试能失败；来源完整无私有内容。
- **证据**：commit `1c88077`（回填 `74d126a`）；`./tools/check` 660 项全绿；`./tools/build drivers` 12 模块 22/22；`tools/xnu-tree verify` 7 patches tree `130a987cedfdeef055307a48909d33c9ec44c267`；kernel CI run `52568190980` 成功（`kernel.macho` 14,006,248 B sha256 `a310bfd2…`、`kernel-manifest.json` validate OK、12 模块 marker 全命中、7 patches `a6aaa16a…`、内核内 `raphael-boot-version`/`raphael-kernel-sha256` 命中）；host CI `52568191056` 成功；新增 `boot/adt`/`boot/integrate.py` `/chosen/raphael-boot-version`+`raphael-kernel-sha256`、XNU 补丁 `core/0006-expose-boot-metadata-from-chosen-for-health-marker.patch`（只读 `kern.raphael_boot_version`/`kern.raphael_kernel_sha256`）、`image/firstboot.py` `/sbin/launchd` 入口与 `/private/var/tmp` 校验、`runtime/src/earlyfix.sh` 健康标记 boot/kernel 字段与 degraded 失败处理、`tests/test_userland_boot.py` 4 项；证据 `调试记录/2026-12-30-tm2-14-userland-boot/`；未测/遗留：真机 `userdata` 挂载后 `/sbin/launchd` 实际执行、AMFI/entitlements、earlyfix 在 iOS 18 用户态读取 sysctl/健康标记、真实 boot image 重建端到端启动（T-M2-16）；SpringBoard/图形/用户态工具二进制未实现。

### T-M2-15 — `tools/device`/`tools/evidence`/`tools/build` 主机侧扩展（冒烟/覆盖层/截图/重启/release 骨架）

- **状态**：done（验收 commit `0a721f7` + 门禁修复 `4ea420b`；`./tools/check` 622 项全绿；`./tools/build drivers` 12 模块 22/22；`runtime` 双构建哈希与 T-M2-13 一致；`build release --dry-run` 明确 NOT READY 且不写文件；未执行真机写操作）
- **依赖**：T-M1-04, T-M1-21
- **目标**：为设备恢复后的 L5/L6 与发布流程准备主机可测工具骨架；本任务不执行任何真机操作。
- **范围**：
  - `tools/device` 扩展（mock/dry-run 优先）：`overlay install|verify|rollback --via ssh` 对接 T-M2-03 事务引擎（默认明确未执行/需真机），`shot`/`reboot`/`smoke` 的受控实现或 dry-run/mock 测试；继续遵守禁止 `oem lock`/`fetch`、getvar 不接管道、写操作确认与恢复提示；未实现能力明确非零。
  - 新增/扩展 `tools/evidence`：从 `调试记录/<date>-<topic>/evidence.json`/release manifest 汇总生成 `status/` 状态矩阵与 `docs/SUBSYSTEMS.md` 校验（或输出机器可读 JSON），不手工堆日志；`tools/build` 增加 `runtime`/`rootfs`/`release` 等子命令骨架与 manifest 校验（按已有工具能力，不假装未实现命令）。
  - host tests 用 mock ssh/transport/fixture 覆盖新子命令/失败路径/脱敏/无写守卫/证据汇总确定性；文档 `docs/HOST-SETUP.md`/`docs/STATUS.md`/`SUBSYSTEMS.md`；不改 `docs/TASKS.md`。
- **非目标**：不连接真机/不写闪存/不执行持久刷入；不替代 T-M2-16 真机验收。
- **验收**：
  - `./tools/check` 全绿；新增 mock tests 通过且能捕获回退/缺确认/管道化/私有泄漏等缺陷；无私有内容入库。
- **证据**：commit `0a721f7`（门禁修复 `4ea420b`：测试中私钥标记改为运行时拼接，未放宽 `tools/check` 扫描）；`./tools/check` 622 项全绿；新增 `tests/test_device_ops.py` 12 项、`tests/test_evidence_tool.py` 7 项、`tests/test_release_tool.py` 8 项；`tools/device` `overlay install|verify|rollback`（`--via local|ssh`、`--confirm`/`--dry-run` 守卫、脱敏/超时恢复提示）、`shot`、`reboot`、`smoke`；`runtime/remote_agent.py`；`tools/evidence` 确定性生成 `status/evidence.json` 与 `status/SUBSYSTEMS.generated.md` 及 `--check-subsystems`；`tools/release` 与 `tools/build release --dry-run`；证据 `调试记录/2026-12-29-tm2-15-tools/`；未测/遗留：真机 SSH overlay/shot/reboot/smoke（T-M2-16）、reboot bootloader/recovery 机制未验证且当前非零拒绝、release 实际产物打包/SHA256SUMS/rollback.json/release.yml/status 文档自动替换未实现、`tools/evidence` 对真实历史缺 `evidence.json` 目录严格校验会报错。

### T-M2-16 — M2 真机 RAM/持久验证与 Gate 证据

- **状态**：todo（需设备恢复在线、T-M1-16 完成、且用户明确确认；写闪存前必须有回退镜像/备份引用/发布 manifest 与用户确认）
- **依赖**：T-M2-01～15, T-M1-16, 设备恢复 + 用户确认
- **目标**：在真机上按单变量协议验证 M2 功能并归档 M2 Gate 证据：主屏/锁屏（CPU 合成）、触控/按键、Settings、SSH/截图/摄像头、rootfs 校验、回退演练、UFS/HFS+ 读写/挂载与 PMIC 电量计/充电输入等。
- **范围**：
  - 先 `tools/device preflight` + 只读基线（当前 boot/回退镜像/备份引用）；RAM 启动优先，任何持久写入前按 `docs/ARCHITECTURE.md` 7.3/L6 逐项确认并记录回退。
  - 一次只变一个变量，预先写假设/预期判决/回退镜像/停止条件；失败按救砖流程；证据归档 `调试记录/<YYYY-MM-DD>-m2-ram-smoke/`（脱敏命令、精简日志、截图/摄像头、`evidence.json`）。
  - 更新 `docs/STATUS.md`/`SUBSYSTEMS.md`；不改 `docs/TASKS.md` 状态。
- **非目标**：不做 M3 GPU/Wi-Fi/蓝牙/Safari 完整验收；不无确认写闪存；不连续盲刷。
- **验收**：
  - M2 Gate 各项有对应日志/截图/摄像头/`evidence.json` 证据；回退演练可执行；无 panic/崩溃循环；记录镜像/内核/ADT/bootargs/runtime/rootfs 哈希与 CI run ID。
- **证据**：待设备恢复并完成后由主控回填。

### T-M2-17 — USB ECM BSD `ue0` ifnet 桥与用户态网络路径（ADR-0009 独立前置）

- **状态**：done（验收 commit `728b73f`，验证回填 `7bea9a7`；`./tools/check` 587 项全绿、`./tools/build drivers` 12 模块 22/22；kernel CI run `52516472585` 成功、host CI `52516472615` 成功，`kernel.macho` 14,005,720 B sha256 `9163d40b…`、12 模块 marker 全命中；`xnu-tree verify` 5 patches 未回归；真机 `ue0`/IPv4/SSH 路径留 T-M2-16）
- **依赖**：T-M1-26
- **目标**：按 `docs/adr/0009-recovery-payload-abi.md` 补齐 XNU 侧 USB CDC-ECM `ue0` 的 BSD `ifnet`/dlil 接入，使 IPv4/默认路由/DNS 与用户态 socket（Dropbear SSH）可用；host 可测、kernel CI 可链接，真机验证留 T-M2-16。
- **范围**：
  - 基于 pinned XNU KPI（`bsd/net/kpi_interface.c`、`bsd/net/dlil.c`、`ether_inet_pr_module.c` 等）与既有 `sm8150_usb_xfer` RX/TX 回调，设计并实现最小 `ue0` ifnet 桥（接口注册/启动、MTU/MAC 运行时注入、RX 到 dlil、TX 到 ECM 帧、队列/背压与错误传播），树内改动经 `tools/xnu-tree` 管理并带 `.license`/`series`/verify；不硬编码真实 MAC/私有地址，不新增未登记 boot-arg/诊断开关。
  - 与 T-M1-26 UDP 5140 日志 sink 共存且不破坏其已验收行为；host 合成后端测试 + mutation（RX/TX 错误传播、接口状态、帧边界、MAC 处理、未初始化拒绝等必须失败）；kernel CI 成功且 manifest 含新 marker/补丁。
  - 更新 `docs/STATUS.md`/`docs/SUBSYSTEMS.md`/`kernel/subsystems/usb/manifest.toml`/模块 README；不改 `docs/TASKS.md`。
- **非目标**：不实现 SSH server/用户态载荷（T-M2-02）；不做 Wi-Fi/USB host/mass storage/USB3；不接触真机/不写闪存；不改已验收 T-M1-26 可移植 API（如需变更先停下报告主控）。
- **验收**：
  - `./tools/check` 全绿、`./tools/build drivers` 通过、`tools/xnu-tree verify` 可复现、kernel CI 成功且 manifest 校验通过；host/mutation 测试能失败；无私有内容入库。
- **证据**：commit `728b73f`（回填 `7bea9a7`）；`./tools/check` 587 项全绿；`./tools/build drivers` 12 模块 22/22（新增 `sm8150_usb_ifnet_host`）；kernel CI run `52516472585` 成功（`kernel.macho` 14,005,720 B sha256 `9163d40b…`、`kernel-manifest.json` validate OK、12 模块 marker 全命中、5 patches `08d7dda1…`）；新增 `drivers/soc/sm8150/usb` `sm8150_usb_ifnet` 可移植核心 + `sm8150_usb_ifnet_xnu.c` XNU `ue0` ifnet/dlil 胶水、UDP 5140 sink 共存、12 个 source mutation 与 glue 测试、`pins/xnu.toml [usb_ifnet]` 30 行号引用；证据 `调试记录/2026-12-29-tm2-17-usb-ifnet/`；未测/遗留：真机枚举后 IPv4/DHCP/默认路由/DNS/ARP/socket/SSH 路径、`IFF_RUNNING` USB 连接事件、`SIOCSIFLLADDR`/multicast filter 编程、用户态 init/overlay/launchd/T-M2-02 payload（T-M2-16 及后续）。

### T-M2-18 — `image/` Apple IPSW rootfs 实际组装（DMG/APFS 提取、PAC 适配、HFS+ 载荷注入→可启动 rootfs）

- **状态**：done（验收 commit `824d6f9`；`./tools/check` 654 项全绿、`./tools/build drivers` 12 模块 22/22、`runtime` 双构建一致、`rootfs --check-layout` OK；真实私有 IPSW 经 pinned QEMU/KVM 构建成功并产出 `artifacts/rootfs/0.1.0/rootfs-base-0.1.0.img`（469G 稀疏、`fsck.hfsplus -n` OK）与 manifest v2；真机挂载/启动/AMFI/entitlements 证据留 T-M2-14/T-M2-16）
- **依赖**：T-M2-04, ADR-0006, T-M2-10（按需；仅当需要 Mach-O/PAC 用户态处理时）
- **目标**：在 T-M2-04 的布局/容器编排骨架上完成真实 Apple iOS 18.7.8 IPSW → 可启动稀疏 HFS+ 根镜像的组装与校验，满足 M2 Gate “`image/build_rootfs.py` 产出可启动 rootfs”。
- **范围**：
  - 准备可重复的受控容器镜像/VM 工具链（含 `unzip`、`hfsprogs` 及所需的 Apple 文件系统提取工具；来源/pin 与许可必须可溯源，缺失则先报告阻塞，不引入来源不明预编译二进制）。
  - 实现/接入 Apple root filesystem 的 DMG/APFS 提取、arm64e PAC 适配（依据公开/本机私有输入与可溯源工具，不复制旧仓脚本/产物）、HFS+ 载荷注入与目录/权限/设备节点初始化；保持宿主不依赖 sudo/loop、输入私有文件不入库/不打印内容、输出只写 gitignored。
  - 产出真实稀疏根镜像 + manifest（大小/sha256/IPSW 指纹/布局/工具版本），在 `T-M2-04` manifest 校验基础上扩展实际组装步骤校验；本机有 IPSW 时可做真实 smoke（记录脱敏证据到 `调试记录/`，产物不入库；完整构建耗时/磁盘预算需在报告写明）。
  - host tests 用合成 fixture + fake/封装工具覆盖各步骤错误传播与确定性；真实 smoke 结果写入 `docs/STATUS.md`，未测项登记；不改 `docs/TASKS.md`。
- **非目标**：不实现 runtime overlay 内容/安装（T-M2-03/13 已完成引擎）；不做用户态 launchd 启动（T-M2-14）；不接触设备/不写闪存；不提交 IPSW/rootfs 镜像/私有文件。
- **验收**：
  - `./tools/check` 全绿；host tests 通过且失败路径明确；如完成真实构建，产出镜像通过布局/manifest/`fsck.hfsplus` 校验并记录哈希与证据路径；工具链/许可来源完整；无私有内容入库。
- **证据**：commit `824d6f9`；`./tools/check` 654 项全绿；`./tools/build drivers` 12 模块 22/22；`runtime` 双构建哈希一致；真实 IPSW（8,683,785,175 B sha256 `aa6426a4…`）经 pinned QEMU/KVM VM 构建（guest 456.3 s，总约 17 min；213,670 文件/207,832 目录/3,134 Mach-O，2,988 文件 PAC 改写并重签/11 kext 保留；firstboot created=4/checked=11）；`artifacts/rootfs/0.1.0/rootfs-base-0.1.0.img` 虚拟 469G/实际约 17.3 GiB sha256 `eaac2125…`、manifest v2 sha256 `5ad7f33e…`、cache_key `7f5b7ce6…`；`artifacts/toolchain/rootfs-vm/{vmlinuz,initramfs.cpio.zst,toolchain.json}`；pins `[rootfs_toolchain]`（Ubuntu curl 固定 digest、apt 包版本、kernel、apfs-fuse/lzfse/ldid 来源）；删除旧 `image/container/assemble_rootfs.sh`；新增 `image/{aea,pacstrip,macho_sign,firstboot}.py`、`image/vm/{Dockerfile,build_toolchain.py,guest_assemble.py,vm_init.sh}`、4 个新增 host test 文件；证据 `调试记录/2026-12-29-tm2-18-rootfs/`；未测/遗留：真机挂载/启动/AMFI/entitlements 行为（T-M2-14/T-M2-16）、APFS xattr（`com.apple.decmpfs` 等）、ARMv8.3 非 PAC 指令（`FJCVTZS` 等）、11 个 `MH_KEXT_BUNDLE` 未重签（当前自研内核不加载 Apple kext）、`.metallib` 原样、`rootfs.yml` 私有 CI 未接入、两份完整真实镜像未逐字节比较。

### T-M2-19 — Userland 方案 B：macOS CI runner Xcode iPhoneOS SDK 构建环境与样例验证

- **状态**：done（验收 commit `a4a05e5` + 回填 `cfadcc2`；`./tools/check` 669 项全绿；`userland.yml` `macos-15-intel` CI run `52605702062` 成功，Xcode 16.4/SDK iphoneos18.5/target arm64e-apple-ios18.0；artifact `userland-examples`：`hello-example` 50,656 B sha256 `201258ac…`、`libexample.dylib` 33,536 B sha256 `9513474b…`、manifest sha256 `46bbbf60…`，`ldid_macosx_x86_64` v2.1.5-procursus8 `-Cadhoc` flags `0x2`、Mach-O arm64e/PAC00/LC_CODE_SIGNATURE 校验通过；双构建字节一致）
- **依赖**：T-M2-10, 用户决策方案 B（2026-12-30）
- **目标**：按用户选择的方案 B，在 macOS CI runner（`macos-15-intel`，Xcode iPhoneOS SDK）落地可复现的真实 arm64e/iOS 用户态构建环境并产出样例 Mach-O 可执行文件与 dylib，验证 `ldid -Cadhoc` + entitlements 签名、Mach-O 校验与 artifact 上传，解除 `T-M2-02`/`T-M2-11`/`T-M2-12` 的真实二进制构建前置。
- **范围**：
  - 扩展 `userland/build_framework.py` 与 `tools/build userland` 对 macOS runner SDK 的支持（显式 SDK/sysroot/target 从 Xcode `xcrun --sdk iphoneos --show-sdk-path` 或显式参数取得；不硬编码个人路径/私有值；非 macOS/缺 SDK 明确失败；保持既有 fake-toolchain host tests 通过）；选择/固定 arm64e 或 arm64 目标、`-miphoneos-version-min` 与链接参数，全部写入 `userland/README.md`/`userland/TOOLCHAIN.md` 并注明方案 B 已选。
  - 新增最小合成样例源（如 hello 可执行文件 + 最小 dylib，源码放 `userland/examples/` 或 `userland/tools/` 骨架，SPDX 完整；不复制旧仓代码），在 macOS CI 上编译为真实 Mach-O、用 pinned `ldid`（必要时为该 runner 固定可复现的 ldid 源码/构建或 macOS 来源，并核验许可/哈希；不得来源不明预编译）做 `-Cadhoc` + entitlements，校验 Mach-O 类型/CPU/LC_CODE_SIGNATURE/entitlements/flags 与确定性（同输入构建 hash 一致或记录合理不确定性），上传 artifact 并记录 sha256。
  - 新增/扩展 `.github/workflows/userland.yml`（或按现有 CI 风格扩展 `kernel.yml`/新 workflow；`macos-15-intel`，触发路径覆盖 userland 相关文件 + workflow_dispatch），workflow 实际运行成功并上传 artifact；不得在仓库提交 SDK/私有文件/构建产物；host 侧测试校验 workflow 配置/框架参数/负例与 mutation 必须失败，接入 `./tools/check`。
  - 更新 `pins/tooling.toml`（如需 ldid macOS 来源或工具版本 pin，必须核验）、`userland/TOOLCHAIN.md`（记录决策 B 与操作步骤）、`userland/README.md`、`docs/STATUS.md`、`docs/SUBSYSTEMS.md`、`docs/HOST-SETUP.md`（如适用）；不改 `docs/TASKS.md`。
- **非目标**：不实现 T-M2-02/11/12 具体工具或 Safari 修复（仅样例/框架）；不提交 SDK/私有输入/二进制；不接触设备/不写闪存；不改已验收模块/检查。
- **验收**：
  - `./tools/check` 全绿；macOS CI workflow 实际成功并产出/校验样例 Mach-O artifact（记录 run ID、artifact 名、sha256、ldid 版本与 flags）；host tests 覆盖缺 SDK/坏输入/签名失败/mutation；无私有内容入库。
- **证据**：commit `a4a05e5`（回填 `cfadcc2`）；`./tools/check` 669 项全绿；`./tools/build drivers` 12 模块 22/22；`./tools/build runtime` 双构建哈希未回归；`userland.yml` CI run `52605702062` 成功（Xcode 16.4 / SDK iphoneos18.5 / `arm64e-apple-ios18.0` / `-miphoneos-version-min=18.0`）；`ldid_macosx_x86_64` v2.1.5-procursus8（3,234,544 B sha256 `d15baf44…`，AGPL-3.0，flags `-Cadhoc` 0x2）；artifact `userland-examples`：`bin/hello-example` 50,656 B sha256 `201258ac…`、`lib/libexample.dylib` 33,536 B sha256 `9513474b…`、`manifest.json` sha256 `46bbbf60…`；Mach-O arm64e/PAC00/LC_CODE_SIGNATURE/entitlements 校验通过、双构建字节一致；新增 `userland/examples/`、`.github/workflows/userland.yml`、`pins/tooling.toml [ldid.macosx_x86_64]`/`macos_runner*`、`tests/test_userland_ci.py`/扩展 `test_userland_toolchain.py`/`test_pins.py`；证据 `调试记录/2026-12-30-tm2-19-userland-ci/`；未测/遗留：真机 AMFI/entitlements/PAC/dyld 执行验证留 T-M2-16；T-M2-02/11/12 具体实现待做；Xcode/SDK 版本随 runner image 变化已记录 canonical/version/哈希。

---

## 7. 待条件任务（不占 M0 首批执行位）

### T-M1-PRE-01 — 设备只读基线与 `device.lock.toml` 补全

- **状态**：done（验收 commit `bf254e9`）
- **依赖**：无（设备连接 + 用户确认只读采集）
- **目标**：连接设备后补齐只读基线：电量/解锁状态/当前 boot 与 rootfs 哈希/回退镜像记录/关键分区备份引用；按现有工具补齐 `boards/raphael/device.lock.toml`（只写本机 gitignored，不打印/入库真实 MAC/序列号）；归档到 `调试记录/<日期>-device-baseline/`。
- **红线**：只读采集，不 flash/erase/format；实际工具入口待 `tools/device` 落地前可用明确命令，但不得写手机闪存。
- **验收**：
  - [x] 基线记录/证据路径：`调试记录/2026-12-28-device-baseline/`、`inputs/device/baseline-2026-12-28.json`、`artifacts/boots/index.json`（current + 3 回退镜像）。
  - [x] `boards/raphael/device.lock.toml` 补齐 `wifi_mac` 与 `[baseline]`（gitignored，0600，不打印/入库）。
  - [x] `./tools/inputs` 65 entries 通过、`./tools/check` 通过；真机 `tools/device state/ssh/preflight` 只读验证通过（`usb-ssh`/`fastboot`/`ok=true`）；未写闪存。
- **证据**：commit `bf254e9`；`调试记录/2026-12-28-device-baseline/{README.md,commands.txt,evidence.json,logs/}`、`inputs/device/getvar-all-20261228-194850.txt`（0600 gitignored，含序列号不打印/不入库）。
