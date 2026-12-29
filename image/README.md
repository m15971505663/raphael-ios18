# image/ — rootfs 底包构建最小链路（T-M2-04）

权威架构：`docs/ARCHITECTURE.md` 6.1；ADR：`docs/adr/0006-rootfs-vm-container-build.md`。
目标：私有 IPSW → 按 `boards/raphael/board.toml [storage]` 几何约束的稀疏 HFS+ 根镜像 +
确定性 `manifest.json`；宿主不依赖 sudo/loop，正式组装经一次性 Linux 容器/VM 接口完成。

## 文件

| 路径 | 作用 |
| --- | --- |
| `image/layout.py` | 消费 `boards/raphael/board.toml` `[storage]`（及 `[boot]` LBA 非重叠校验）计算/校验根分区与稀疏 HFS+ 镜像布局；`validate`/`show` CLI |
| `image/build_rootfs.py` | IPSW 路径/指纹（size、sha256、ZIP 容器）校验、解包/组装编排、ADR-0006 一次性容器驱动接口、`--dry-run`、原子输出与 `manifest.json` 校验 |
| `image/container/assemble_rootfs.sh` | 一次性容器内 helper：参数/工具/指纹校验、ZIP 解包；当前在 HFS+ 载荷组装前显式拒绝（exit 4），不输出不完整镜像 |
| `image/tests/.gitkeep` | 骨架占位（测试在仓库根 `tests/test_image_rootfs.py`） |

## 布局事实与来源（不复制常量）

- 根分区/几何/扇区大小/文件系统全部来自 `boards/raphael/board.toml [storage]`：
  `root_partition`、`root_fs = hfsplus`、`root_lba_start/end`、`sector_size`、
  `root_size_bytes`（必须等于 `(root_lba_end - root_lba_start + 1) * sector_size`）。
- `[boot]` 的 `partition_lba_start/end` 与 `[storage].boot_size_bytes` 用于 boot/root
  分区非重叠与大小一致性校验（真实板级事实来源见 `board.toml` 的 `[*.sources]`）。
- 稀疏镜像虚拟大小严格等于根分区字节数（`sparse = true`）；不重采样/缩放分区。
- HFS+ 结构常量（代码注释与 `image/layout.py`）：
  - volume header 偏移 `1024` 字节、长度 `512` 字节；alternate volume header 位于
    `image_size - 1024`：Apple Technical Note TN1150, HFS Plus Volume Format。
  - 最小卷大小 `512 KiB`：hfsprogs `mkfs.hfsplus` 的约束（本机实测错误
    `partition is too small (minimum is 512 KB)`，`image/layout.py` 用于提前拒绝）。
- 非法输入明确失败：非 2 的幂/小于 512 的 sector、LBA 反向/溢出、root 大小不一致、
  非 `hfsplus`、非法分区名、boot/root 同名/重叠、boot LBA 大小不一致、镜像小于 HFS+
  最小卷大小、`image_size_bytes` 不等于分区大小。

## 命令

```sh
# 仅校验板级 rootfs 布局（无私有输入/容器/特权；host.yml 运行此步）
./tools/build rootfs --check-layout

# 计划/校验：读取并按 8 MiB 块流式计算 IPSW 指纹，检查 ZIP 容器、容器引擎版本、
# 宿主 fsck.hfsplus，输出布局与完整容器命令；不写任何文件
./tools/build rootfs --dry-run --ipsw <private.ipsw> \
  [--expected-sha256 <hex>] [--expected-size <bytes>] [--json]

# 构建（ADR-0006 一次性容器；输出只在 gitignored artifacts/ 或显式 gitignored 目录）
./tools/build rootfs --ipsw <private.ipsw> --output artifacts/rootfs/0.1.0 \
  [--git-commit <40hex>] [--container-engine docker] \
  [--container-image ubuntu:24.04] [--timeout 14400]

# 校验已有 manifest（可选同时核对镜像文件大小/sha256）
./tools/build rootfs --validate-manifest artifacts/rootfs/0.1.0/manifest.json \
  --image artifacts/rootfs/0.1.0/rootfs-base-0.1.0.img
# 等价的直接入口：python3 image/build_rootfs.py build|validate-manifest ...；
# build_rootfs.py 也接受省略 build 的 --dry-run/--ipsw 形式。
```

输出（原子发布，失败不留半成品）：默认 `<root>/artifacts/rootfs/<VERSION>/`，
含 `rootfs-base-<VERSION>.img` 与 `manifest.json`。构建在输出父目录下的临时目录中完成，
成功后才替换目标目录；失败清理临时目录并保留原有输出目录。IPSW 与输出均不得落在
仓库 tracked 路径（私有输入限 gitignored `inputs/` 或仓库外；输出限 gitignored
`artifacts/` 或仓库外）。

## manifest.json（schema_version = 1）

- `kind = "raphael-rootfs-base"`、`version`、`commit`、`time_policy`（确定性：无墙钟、
  JSON 键排序、不含私有绝对路径）。
- `inputs.board.sha256`（`boards/raphael/board.toml`）、`inputs.assembly_script.sha256`；
- `ipsw = {size, sha256, format: "zip"}`（指纹/大小）；
- `layout`（分区/LBA/扇区/镜像字节数/稀疏/HFS+ header 偏移）；
- `container = {engine, engine_version, image, network: "none"}`；
- `tools = {build_rootfs: 1, python, platform, fsck_hfsplus}`；
- `image = {filename, size, sha256, sparse: true}`（输出大小/sha256）；
- `cache_key`：对 `{schema_version, kind, version, inputs, ipsw, layout, container_image}`
  规范化 JSON 的 sha256（同输入/工具版本可判定缓存兼容；校验器会重算防止篡改）。
`validate_manifest` 严格校验字段集合/类型/关系/`cache_key`，并可选核对镜像大小与 sha256。

## ADR-0006 容器驱动与当前能力边界

- `ContainerDriver` 构造确定性 argv（不拼 shell）：`<engine> run --rm --pull=never
  --network none --read-only --cap-drop ALL --security-opt no-new-privileges --tmpfs
  /tmp:... --user <uid>:<gid> -v <ipsw>:/input/ipsw:ro -v <helper>:/opt/raphael/...:ro
  -v <workdir>:/workspace:rw --workdir /workspace --entrypoint /bin/bash <image> ...`；
  挂载路径含 `:` 明确拒绝。超时杀进程组并传播；stderr/错误信息对根目录/私有路径脱敏。
- 宿主后校验（ADR-0006 轻量校验）：输出必须是常规文件、大小等于布局 `image_size_bytes`、
  计算 sha256，并运行宿主 `fsck.hfsplus -n <image>`（失败非零、缺失明确失败）。
- 默认容器镜像 `ubuntu:24.04`（`docs/HOST-SETUP.md` 已测），当前不含 `unzip`/`hfsprogs`；
  helper 需要 `sha256sum`/`stat`/`unzip`/`mktemp`/`rm`，缺失时容器内明确报
  `missing required container tool`。完整组装需要包含 `unzip`、`hfsprogs`（`mkfs.hfsplus`/
  `fsck.hfsplus`）及受控 HFS+ 组装工具链的准备镜像（或 VM 内内核 HFS+）；不得通过宿主
  sudo/loop 绕过 ADR-0006。
- **未实现（明确失败，不伪称完成）**：Apple root filesystem 的 DMG/APFS 提取、arm64e
  PAC 适配、HFS+ 载荷注入。`assemble_rootfs.sh` 完成指纹校验与 ZIP 解包后以 exit 4
  `unsupported: ... refusing to publish incomplete rootfs` 拒绝发布镜像。
  这表示 T-M2-04 只落地布局/校验/编排/清单/干跑与合成驱动测试；完整 8.68 GB IPSW 构建
  未在本任务执行，真实可启动 rootfs 产出留待后续 Apple 提取/PAC 组装与 T-M2-14。
- 容器 helper 退出码：1 输入/指纹失败，2 用法/解包失败，3 缺工具，4 未实现组装拒绝。

## 测试

`tests/test_image_rootfs.py`（接入 `./tools/check`，合成 fixture，不依赖私有输入/网络/真机）：
布局计算/真实 board.toml 对照/非法几何、分区、大小、HFS+ 头、布局字典篡改；IPSW 缺失/
空/坏 ZIP/截断/零条目/指纹不匹配/错误期望哈希；容器命令确定性/隔离挂载只读/无 shell/
冒号路径拒绝、驱动版本/失败/超时/缺失；构建成功确定性双构建字节一致、manifest 校验与
20+ 项 mutation、失败不留半成品且保留旧输出、路径越界拒绝；`tools/build rootfs`
`--check-layout`/`--dry-run`/`--validate-manifest`/缺参；helper 参数/缺工具/坏指纹/
解包失败/未实现显式拒绝。
