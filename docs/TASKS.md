# 任务看板（TASKS）

> 更新时间：2026-12-28
> 当前阶段：**M0 工程底座**
> 架构依据：[`ARCHITECTURE.md`](ARCHITECTURE.md) 第 10 节；高层状态：[`STATUS.md`](STATUS.md)

本文件是主控会话与执行会话之间的任务队列。高层进展仍写入 `docs/STATUS.md` / `docs/SUBSYSTEMS.md`，本文件只维护任务拆分、依赖、验收和派发状态。

---

## 1. 工作流与规则

1. 用户在**主控会话**索取任务；主控给出任务 ID + 执行提示（见下方模板）。
2. 用户**新开执行会话**粘贴提示；执行会话只做该任务，不跨任务扩展范围。
3. 执行会话结束前：运行验收命令、提交并推送（遵循 `AGENTS.md`）、更新相关文档/证据，并返回固定报告。
4. 用户回到主控会话报告“任务 ID + 结果 + commit/证据路径”；主控检查 `git log`/`git diff`、验收命令和证据，通过后才更新本看板状态。
5. 默认**串行**执行：同一时间只允许一个执行会话修改本仓库；并行仅限只读调研/审查，设备操作永远串行。
6. 状态值：`todo`（待派发）· `doing`（已派发，执行中）· `review`（执行完成，待主控验收）· `done`（已验收）· `blocked`（有明确阻塞）。
7. **`docs/TASKS.md` 状态由主控更新**；执行会话不要修改任务状态，只更新任务要求改动的 `STATUS.md`/`SUBSYSTEMS.md`/代码/测试/证据。
8. 每个任务必须满足：`./tools/check` 通过、新增测试能抓到缺陷、无私有/敏感内容入库、证据可追溯；否则退回执行会话或记为 `blocked`。
9. 一个任务若发现范围过大，执行会话应立即停下报告，由主控拆成子任务，不硬塞进同一会话。

### 执行会话开场模板

```text
工作目录：/home/zengfan/文档/默认项目/k20pro/raphael-ios18
先读 AGENTS.md、docs/ARCHITECTURE.md、docs/STATUS.md、docs/SUBSYSTEMS.md、docs/TASKS.md，并加载 skill raphael-ios18-dev。

执行任务：<T-M0-xx 标题>
只做 docs/TASKS.md 中该任务卡的范围；不修改 docs/TASKS.md 状态。
完成后提交并 push，返回固定报告。
```

### 执行会话返回报告模板

```text
任务：T-M0-xx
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

## 3. 任务卡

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

## 4. 待条件任务（不占 M0 首批执行位）

### T-M1-PRE-01 — 设备只读基线与 `device.lock.toml` 补全

- **状态**：blocked（当前设备未通过 USB 连接；连接后派发）
- **依赖**：无（设备连接 + 用户确认只读采集）
- **目标**：连接设备后补齐只读基线：电量/解锁状态/当前 boot 与 rootfs 哈希/回退镜像记录/关键分区备份引用；按现有工具补齐 `boards/raphael/device.lock.toml`（只写本机 gitignored，不打印/入库真实 MAC/序列号）；归档到 `调试记录/<日期>-device-baseline/`。
- **红线**：只读采集，不 flash/erase/format；实际工具入口待 `tools/device` 落地前可用明确命令，但不得写手机闪存。
- **验收**：基线记录/证据路径、`tools/inputs`/`tools/check` 通过、不改 `docs/TASKS.md` 状态；主控验收后更新为 done。
