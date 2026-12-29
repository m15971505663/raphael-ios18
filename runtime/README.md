# runtime/ — 声明式 rootfs 覆盖层引擎（T-M2-03）

`runtime/overlay.toml` 是 rootfs 改动的唯一声明入口；`runtime/build.py`
负责确定性构建，`runtime/transaction.py` 负责设备侧事务化
install/verify/rollback（`docs/ARCHITECTURE.md` 6.2）。本仓已存在用于
规则校验的公开 `boards/raphael/firmware.toml`；真实 overlay 内容条目由
T-M2-13 填充，`runtime/overlay.toml` 当前仍为空清单。

## 构建

```sh
./tools/build runtime --root . --version 0.1.0 --output artifacts/runtime/0.1.0
# 等价：
python3 runtime/build.py build --root . --version 0.1.0 --output artifacts/runtime/0.1.0
```

可选参数：`--overlay <path>`、`--firmware-lock <path>`（本机 gitignored
lock 覆盖；默认 `<root>/boards/raphael/firmware.lock.toml`）、
`--ldid <path>`（Mach-O `-Cadhoc` 签名工具；默认 PATH 中的 `ldid`）。

输出到 `<output>`：`manifest.json`、`payload/`、`runtime.tar`。tar 使用
USTAR、成员按路径排序、`mtime=0`、`uid=gid=0`、`uname=gname=""`、
payload 成员权限归一化 `0644`（真实目标权限只在 manifest 中并安装时应用）。
同输入双次构建 `manifest.json`/`runtime.tar` 字节一致。

manifest（`schema_version = 1`）包含：`version`、`overlay_sha256`、
`firmware_rules_sha256`、`entries`。每个条目记录 id/kind/target/权限/哈希/
签名或生成物哈希；不包含任何私有 lock 路径、值或固件源路径。

### `overlay.toml` schema（`schema_version = 1`，严格拒绝未知键）

公共字段：`id`（`[A-Za-z0-9][A-Za-z0-9._-]*`，唯一）、`kind`、可选
`description`、`source_refs`（非空字符串列表）。除 `firmware-stage` 外
`target` 必填且必须是规范化绝对路径（无 `.`/`..`、无双斜杠/控制字符，
不得落在 `/private/var/tmp/raphael-overlay-backup` 内，不得使用保留临时
后缀 `.raphael-overlay-tmp`），全局唯一（含 firmware 展开后的目标）。

| kind | 字段 | 语义与确定性输出 |
| --- | --- | --- |
| `file-replace` | `target`、`source`（仓库内公开相对路径，拒绝 `inputs/` 与私有 lock）、`owner`（`user:group`）、`mode`（`0001..0777` 八进制字符串）、可选 `sign` | 构建读取 source 放入 `payload/<target>`。若 source 是 Mach-O，必须提供 `sign = { flags = "-Cadhoc"[, entitlements = "<repo 相对 plist>"] }`，构建用 ldid 以 `-Cadhoc`（有 entitlements 时加 `-S <file>`）签名，manifest 记录 `signature{type,flags,entitlements,source_sha256,signed_sha256}`；非 Mach-O 禁止 `sign`（脚本按原字节安装）。缺 ldid 明确失败，不伪造签名。 |
| `symlink` | `target`、`link_target`、`owner` | 安装时创建 `target -> link_target`；绝对或相对路径均拒绝 `.`/`..`/空段。 |
| `service-policy` | `target`（`.plist`）、`services = [{ label, enabled = bool, visible = bool? }]`、可选 `owner`/`mode` | 声明式 LaunchDaemon 启用/禁用/可见性。构建确定性生成策略片段 `payload/generated/<id>.plist`（canonical binary plist：`{label: {"Disabled": !enabled, "Hidden": !visible}}`，按 label 排序），manifest 记录 `services`、`policy_format = "service-policy-v1"` 与 `generated{payload_path,sha256,size,format}`。安装时只对**已存在**目标 plist 合并：每个 label 必须已是 dictionary；保留该 dictionary 其他键，仅设置 `Disabled`/`Hidden`；不伪造/重建缺失的 Apple plist 或服务条目。`owner`/`mode` 省略时保留目标现有元数据。 |
| `plist-edit` | `target`（`.plist`）、`set = [{ path = [非空键...], value = typed }]`、`delete = [{ path = [非空键...] }]`（至少一项；路径不得重复或互为前缀）、可选 `owner`/`mode` | 对现有 plist 做确定性 typed 修改（支持 bool/int/float/str/list/dict；拒绝 TOML 日期/NaN/Inf）。构建把校验并排序后的操作写入 manifest（`plist_format = "binary"`），不生成替身文件；安装时要求目标已存在、`delete` 路径存在、`set` 父路径均为 dictionary，按操作生成 canonical binary plist（`sort_keys=True`）并原子替换。`owner`/`mode` 省略时保留目标现有元数据。 |
| `firmware-stage` | `group = ["wifi", ...]`（规则声明的组名，唯一） | 从 `boards/raphael/firmware.toml` 读取组规则（destination/mode/owner），从本机 gitignored `firmware.lock.toml` 读取 `[[file]]`（group/path/size/sha256），逐项校验存在/大小/SHA-256 后复制到 `payload/<destination>/<filename>`；manifest 只记录 group、目标路径、size、mode、owner、sha256 与 `rules_sha256`，不记录 lock 源路径/内容，错误信息也不打印私有路径或摘要值。未声明组、无匹配 lock 条目、路径穿越、校验失败均拒绝。 |

路径穿越（`target`/`source`/`link_target`/firmware 目标/组 destination）与
重复 target/id、未知 kind/字段、缺字段/坏类型都会在构建前失败且不留下
半成品输出。

### 固件规则

`boards/raphael/firmware.toml` 为公开 schema：`schema_version = 1`，
`[groups.<name>]` 含 `destination`、`mode`、`owner`，可选 `source_refs`。
真实固件路径与 SHA-256 只存在本机 gitignored `firmware.lock.toml`；测试
使用合成 fixture（临时 root 下的假固件字节与假 lock），不依赖真实私有输入。
`tools/check` 静态校验 `firmware.toml`，不会读取私有 lock。

## 设备侧事务（默认不连接真机）

`runtime/build.py install|verify|rollback` 必须显式指定 transport；本地
离线/夹具 transport 用 `--transport local --root <dir>`（`LocalTransport`
把设备绝对路径映射到 `<dir>`，不执行 shell/SSH）。未指定 transport 时
命令直接报错返回 2，不会连接任何设备或硬编码私有路径/口令。

```sh
python3 runtime/build.py install  --package artifacts/runtime/0.1.0 --transport local --root /tmp/rootfs-fixture --json
python3 runtime/build.py verify   --package artifacts/runtime/0.1.0 --transport local --root /tmp/rootfs-fixture
python3 runtime/build.py rollback --version 0.1.0 --transport local --root /tmp/rootfs-fixture
```

### Transport 接口（可注入）

`transaction.py` 只依赖对象上的方法，不拼 shell、不落密钥：

- `stat(path) -> Meta|None`：`Meta(kind="file"|"symlink"|"dir"|"other",
  mode, owner, size, link_target)`，使用 lstat 语义。
- `read_bytes(path)`、`readlink(path)`、`write_file(path, data, mode, owner=None)`、
  `symlink(link_target, path, owner)`、`remove(path)`、`rename(src, dst)`、
  `ensure_dir(path) -> [created_dirs]`、`rmdir_if_empty(path) -> bool`。

设备/测试可注入 `LocalTransport`、模拟 SSH transport 或内存/故障注入
transport；测试只使用临时目录/内存实现，不执行真实远程写操作。后续真机
SSH transport 与端到端运行归 T-M2-16。

### install 协议

1. **包完整性校验（只读）**：接受目录（`manifest.json`+`payload/`）或
   `runtime.tar`；校验 manifest schema、条目类型/路径/目标唯一性、payload
   路径无穿越/非 symlink、每个 payload 的 size/sha256、service-policy
   生成 fragment 与 services 一致。
2. **只读预检**：解析目标现有 plist 并计算预期变更（缺目标/缺 label/缺
   delete 路径/坏 plist/父路径非目录/备份目录已存在均失败），此阶段不写
   任何文件。
3. **写前备份**：创建 `/private/var/tmp/raphael-overlay-backup/<ver>/`，
   把现有目标（file 字节、symlink link_target、mode/owner/类型与计划创建
   目录）写入 `files/NNNN` 与 `backup.json` 并回读校验；不存在的目标记
   `existed=false`。备份完成前不改动任何目标。
4. **事务应用**：按 target 排序；先写临时路径（`<target>.raphael-overlay-tmp`，
   应用 mode/owner）并回读，再 `rm` 目标（HFS+ 签名缓存规避）、`rename`
   临时文件到目标，回读 sha256/元数据。symlink 走 symlink 临时项；plist
   类先对现有字节做确定性变换再走同一临时文件流程。
5. **提交**：全部目标回读通过后才写 `applied.json`（版本、manifest sha256、
   每个目标的最终 sha256/link_target/mode/owner、创建目录）。
6. **自动回滚**：备份完成后任一阶段（应用/回读/applied.json 写入）失败，
   按备份逆序恢复原有 file/symlink（重写前校验备份 blob 完整性）、删除
   新创建的目标与空目录、删除 `applied.json`，并把过程写入
   `install.log`/`rollback.log`；随后返回错误（`rolled_back` 标记）。

### verify

`verify_overlay(transport, package)` 对照包 manifest 检查 live 状态并输出
JSON `{"checked": N, "errors": [...], "ok": bool}`（CLI 始终打印 JSON，
退出码 0/1）：

- `file-replace`/`firmware-stage`：普通文件、sha256、mode、owner；
- `symlink`：symlink 类型、link_target、owner；
- `service-policy`：目标 plist 中每个 label 的 dictionary 存在且
  `Disabled`/`Hidden` 类型与值符合声明；声明的 owner/mode；
- `plist-edit`：每个 set 路径值按 plist 类型严格匹配（bool 与 int 区分）、
  delete 路径不存在；声明的 owner/mode；
- 包本身校验失败直接 `checked=0, ok=false`。

### rollback

`rollback_overlay(transport, version)` 读取
`/private/var/tmp/raphael-overlay-backup/<ver>/backup.json`，逆序恢复有备份
的目标（先校验 backup blob sha256/size）或删除安装前不存在的目标，移除安装
创建且为空的目录与 `applied.json`，追加 `rollback.log`，成功时写
`rolled_back.json`；备份目录与日志保留作审计。缺失/坏备份清单明确失败。

## 测试

- `tests/test_runtime_overlay.py`：overlay schema/各 kind 正负例、ldid
  签名（fake ldid fixture）、固件 fixture 与私有值不泄漏、确定性双构建、
  路径穿越/未声明组/重复目标/未知 kind、工具链负例、`firmware.toml` 校验、
  mutation/负例。
- `tests/test_runtime_transaction.py`：内存/临时目录 transport 覆盖全部
  kind 安装、verify 逐项篡改失败、rollback 恢复、备份/应用各阶段故障自动
  回滚、包篡改/恶意 tar 路径拒绝、命令/路径注入安全、CLI 本地 transport
  与 mutation。

## 限制（非本任务范围）

- 不填充真实 overlay 内容条目（T-M2-13）；不在真机执行
  install/verify/rollback（T-M2-16）。
- `service-policy` 只定义/合并引擎级 `Disabled`/`Hidden` 语义，真实服务
  清单与验证仍需 T-M2-13/T-M2-16 结合设备取证。
- 旧备份目录按版本保留；重复安装同版本会在只读预检失败，需先回滚或使用
  新版本（后续清理/保留策略单独立项）。
- ldid 签名输出确定性依赖固定的 ldid pin；本任务测试用合成 Mach-O 与 fake
  ldid，不调用真机/真实 Apple 二进制。
