# 当前状态

> 更新时间：2026-12-28
> 阶段：**M0 工程底座**
> 任务队列与任务卡见 [`docs/TASKS.md`](TASKS.md)（任务看板）；下一待派发任务为 `T-M0-04`。

## 已完成

- 建立全新干净仓库 `raphael-ios18/`（不依赖旧仓代码/补丁/rootfs 产物）。
- 架构方案：`docs/ARCHITECTURE.md`。
- 开发入口：`AGENTS.md`。
- 许可证：BSD-2-Clause-Patent（`LICENSE`）；初始基线已提交并推送至私有远端 `origin/main`。
- `docs/SUBSYSTEMS.md` 初始子系统表。
- `tools/check` 基线门禁 + `tests/test_check.py`：禁止旧仓引用进入代码/配置、禁止 `stage-*.sh`、禁止诊断/临时 boot-arg 进入 `daily`、禁止私钥/硬编码口令、禁止私有输入/产物/固件与 lock 文件入库、TOML/JSON 语法检查。
- `tools/inputs` 私有输入校验器 + `tests/test_inputs.py`：按本机 `boards/raphael/firmware.lock.toml`（gitignored）校验固件/Apple 输入/备份 manifest。
- 私有输入已准备并校验（全部在 `inputs/`，gitignored）：
  - iOS 18.7.8 iPhone11,8 (22H352) IPSW：8,683,785,175 B，SHA256 `aa6426a4…` 校验通过；
  - D22AP 模板（iPhone10,3 16.7.16 20H392 的 `DeviceTree.d22ap.im4p`）：ZIP CRC32 + IM4P/lzfse 校验，`base-d22ap.adt` 186,084 B SHA256 `9e670987…`；
  - 固件 61 个文件（wifi 39 / bt 2 / adsp 15 / gpu 5）全部 SHA256 校验通过；
  - 关键分区备份 `MANIFEST.sha256` 52/52 通过；官方线刷包 SHA256+MD5 通过；原 GPT 备份哈希已记录；
  - 本机私有 lock：`boards/raphael/firmware.lock.toml`、`boards/raphael/device.lock.toml`（均 gitignored）。
- 关键架构决策已定并写入 `docs/adr/`（ADR-0001~0008）：
  - 引导链全部自研重写（stage0/UEFI/菜单/DarwinLoader/DarwinBoot，不复用上游 Aloha/UniXNU/DarwinBoot）；
  - GPU 用户态自研 TurnipMetal 式（内核驱动 + driver/backend/compiler 分层）；
  - Wi-Fi 后端采用 mainline mac80211/cfg80211 + wpa_supplicant；
  - 外部驱动模块 + 最小树内补丁模型（M0 spike 验证链接 hook）；rootfs 一次性 VM/容器构建；BSD-2-Clause-Patent；main + 特性分支；私有输入 gitignored。
- 主机与 CI 环境已就绪（详见 `docs/HOST-SETUP.md`）：
  - `tools/preflight` 全绿：Python 3.12、clang、ldid `v2.1.5-procursus8`（`~/.local/bin/ldid`）、mtools、`mkfs/fsck.hfsplus`、lzfse、zstd、unzip、QEMU 8.2.2、Docker 29.1.3、`/dev/kvm` 读写可用、磁盘余量约 349 GiB；
  - GitHub Actions：`host.yml` 已通过；`macos-15-intel` 探测通过（macOS 15.8.3 / Xcode 16.4 / Apple clang 17.0.0 / 15 GiB RAM / 104 GiB avail）；
  - rootfs 构建策略：一次性 Linux VM/容器（不依赖宿主 sudo loop mount）。
- 文档口径同步与 `VERSION`（`0.1.0`，T-M0-01，验收 commit `a3bebb4`）：按 ADR-0003/0004/0005 修正 STATUS/SUBSYSTEMS/AGENTS/ARCHITECTURE/README 中与自研引导链、自研 TurnipMetal 式 GPU、mainline mac80211 + wpa_supplicant Wi-Fi 冲突的表述；`AGENTS.md`/`README.md`/`docs/STATUS.md` 均指向 [`docs/TASKS.md`](TASKS.md)。
- 源锁定 `pins/*.toml`（T-M0-02，验收 commit `c3be5b4`）：新增 `pins/{xnu,boot,linux-reference,wifi,gpu-userland,tooling}.toml`，锁定 XNU `xnu-11215.81.4`（annotated tag/deref commit）、darwin-xnu-build、macOS runner 记录、自研引导链参考规范/Apple D22AP 输入声明、Linux/raphael DTS 参考、mainline cfg80211/mac80211 + wpa_supplicant 2.11、Mesa 24.3.0/LLVM 19.1.0、ldid `v2.1.5-procursus8` 与 Python 依赖/主机工具基线；新增 `tests/test_pins.py` 校验 pin 完整性、格式与私有路径泄漏。
- `boards/raphael/board.toml` 核心 schema（T-M0-03，验收 commit `f85929a`）：`schema_version = 1`，覆盖 `project`（name/device/soc）、`adt`（D22AP 逻辑模板引用与模型/兼容/产品名/crypto-hash 等身份字段）、`memory`（bootloader 上报物理 RAM、XNU owned window 基线）、`storage`（UFS、`boot`/`userdata` 分区、LBA/大小/HFS+ 根卷）；每个关键数字带 `sources` 引用（`linux:` 固定 pin 路径+行号、`apple:` 模板逻辑属性、`spec:` 仓库规范、`evidence:` 工作区证据）；`tools/check` 扩展校验 section/`schema_version`/类型/来源格式/存储几何自洽/私有值泄漏，新增 `tests/test_board.py` 覆盖缺 section、缺来源、坏来源、非法类型、几何不一致、私有 MAC/路径泄漏等失败用例；取证记录 `调试记录/2026-12-28-board-toml/`。

## 待办（M0）

- [x] `VERSION`（`0.1.0`）与文档口径同步（T-M0-01，验收 commit `a3bebb4`）。
- [x] `boards/raphael/board.toml` 核心 schema（身份/ADT/内存/存储，含来源引用）（T-M0-03，验收 commit `f85929a`）。
- [ ] `boards/raphael/board.toml` 外设字段（display/touch/platform power/keys/usb/wifi/bt 等，T-M0-04）。
- [x] `pins/*.toml`：自研引导链参考规范/测试基线、XNU、Linux 参考、工具链、Wi-Fi/GPU 参考来源、Apple 输入声明（T-M0-02，验收 commit `c3be5b4`）。
- [x] `tools/check` 基线版本（禁项/敏感内容/启动参数/语法）+ `tests/`；后续随 schema/依赖规则扩展（已含 T-M0-03 board schema 校验）。
- [ ] `tools/xnu-tree` sync/verify/export 原型 + 主机测试。
- [ ] `pins/` 下载校验工具 `tools/fetch-inputs`。
- [ ] `tools/build` preflight + runtime 最小骨架。
- [ ] macOS CI：vanilla XNU 编译 + 最小外部模块链接 hook → `kernel-manifest.json`。
- [ ] `boot/adt`、`boot/pack` 最小生成/校验/打包 + 测试。

## 待取证项（board.toml）

- `[memory].xnu_owned_size = 0xbe000000` 目前仅采用 `docs/ARCHITECTURE.md` 附录 A.1 的架构基线；未在新仓流程中从真机/ADT 重新测量，待 M1 引导链/ADT 真机冒烟时复测并更新 `board.toml` 来源。
- ADT 生成所需其余 `/chosen` 身份/安全字段（`chip-id`、`unique-chip-id` 实际值、`display-scale`、`osenvironment` 等）待 T-M0-10 前按 Apple 模板/真机证据补齐。
- 外设事实（display/touch/power/usb/wifi/bt 等）按任务划分留给 T-M0-04，不在本任务填。

## 私有输入准备（仓库外/`inputs/`，不入库）

- [x] iOS 18.7.8 iPhone11,8 (22H352) IPSW 与 SHA256（8.68 GB，校验通过）。
- [x] Apple D22AP ADT 模板（`DeviceTree.d22ap.im4p` + `base-d22ap.adt`，校验通过）。
- [x] Wi-Fi/ADSP/BT/GPU 固件盘点、复制到 `inputs/firmware/` 并生成 SHA256 manifest + 本机 lock（61 个文件全部通过）。
- [x] 关键分区备份 `MANIFEST.sha256` 52/52、官方线刷包 SHA256+MD5、原 GPT 备份哈希校验。
- [ ] 当前设备状态/回退镜像现场记录（设备当前未连接；连接后补齐 `device.lock.toml` 并做一次只读 preflight）。
- 说明：私有输入细节见本地 `inputs/README.md`、`inputs/manifests/verification.txt` 与 `boards/raphael/firmware.lock.toml`（均 gitignored）。

## 设计线索（来自旧 `tools/device.py` 审查，不复制旧代码）

- 日志输出路径必须绝对化，避免子进程 chdir 后写到错误目录。
- `fastboot boot` 的 `OKAY` 可能出现在 stderr，判定需合并 stdout/stderr 输出。
- 后续实现新 `tools/device` 时应体现以上行为；旧仓代码按重开发前提丢弃。

## 变更记录

- 2026-12-28 T-M0-01：按 ADR-0003/0004/0005 同步文档口径；新增 `VERSION`（`0.1.0`）；接入 `docs/TASKS.md` 任务看板入口；待办移除已完成的 `host.yml` 项。
- 2026-12-28 T-M0-02：新增 `pins/*.toml` 源锁定与 `tests/test_pins.py` 主机测试；更新 pins 待办为已完成；验收 commit `c3be5b4`。
- 2026-12-28 T-M0-03：新增 `boards/raphael/board.toml`（核心 schema + `sources`）与 `tests/test_board.py`；`tools/check` 增加 board schema/来源/几何/敏感值校验；登记 `xnu_owned_size` 等待取证项；验收 commit `f85929a`。

## 已知限制/决定

- 旧仓代码、补丁、脚本、rootfs 覆盖、产物不复用。
- 5G WCN3990 闭源固件与真关机问题不在 M0 范围，后续按根因流程登记/排查。
- 旧迁移仓 `../UniXNU-raphael-next` 已加 `DEPRECATED.md` 并打 tag `archive-20261228` 归档（该仓本地无 GitHub 远端可用）；旧主仓 `../UniXNU-raphael-iOS18-K20Pro` 保留不动，继续作为手机当前系统/救砖来源直到新系统验收。
- branch 策略：`main` + 短生命周期特性分支，不设长期 `dev` 分支，不做 GitHub 分支保护。
