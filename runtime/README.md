# runtime/ — 声明式 rootfs 覆盖层引擎（T-M2-03）

`runtime/overlay.toml` 是 rootfs 改动的唯一声明入口；`runtime/build.py`
负责确定性构建，`runtime/transaction.py` 负责设备侧事务化
install/verify/rollback（`docs/ARCHITECTURE.md` 6.2）。T-M2-13 已填充
最小真实覆盖集（`runtime/overlay.toml` + `runtime/src/`）：launchd 禁用
策略/缓存 plist 编辑、时区 symlink、earlyfix 脚本与早启 LaunchDaemon、
以及按公开 `boards/raphael/firmware.toml` 组规则 staging 的本机固件。
真实覆盖集含 `firmware-stage`，构建需要本机 gitignored
`boards/raphael/firmware.lock.toml`；`./tools/check` 的主机测试使用合成
fixture，不依赖真实私有输入。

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
| `service-policy` | `target`（`.plist`）、`services = [{ label, enabled = bool, visible = bool? }]`、可选 `layout = "service-dict" \| "disabled-map"`（默认 `service-dict`）、可选 `owner`/`mode` | 声明式 LaunchDaemon 启用/禁用/可见性。`layout = "service-dict"`：目标 plist 根为 `label -> dictionary`（如缓存 job 字典），生成策略片段 `{label: {"Disabled": !enabled, "Hidden": !visible}}`，安装只合并已存在 dictionary 的 `Disabled`/`Hidden` 并保留其他键。`layout = "disabled-map"`：目标 plist 根为扁平 `label -> bool`（Apple `/private/var/db/com.apple.xpc.launchd/disabled.plist`），生成片段 `{label: !enabled}`（`visible = false` 被拒绝），安装/校验按 bool 严格匹配，已有非 bool 条目失败，缺失 label 可新增。两种 layout 都按 label 排序写入 manifest `services`/`layout`/`policy_format = "service-policy-v1"` 与 `generated{payload_path,sha256,size,format}`；不伪造/重建缺失的 Apple plist。`owner`/`mode` 省略时保留目标现有元数据。 |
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
`tools/check` 静态校验 `firmware.toml`，不会读取私有 lock。真实
`runtime/overlay.toml` 当前请求 `["wifi", "bt", "adsp", "gpu"]` 四组；
`private_nv` 规则已声明但本机 lock 尚无条目，故未纳入本次 staging（待私有
NV 输入就绪后单独立项），缺请求组条目时构建明确失败。

## 真实覆盖集（T-M2-13）

| id | kind | 目标 | 依据/行为 |
| --- | --- | --- | --- |
| `earlyfix-script` | `file-replace` | `/usr/local/libexec/raphael-earlyfix` | `runtime/src/earlyfix.sh`（0755 root:wheel），重启注入；幂等执行 rowalign sysctl、容器 `nobody(4294967294):000` 修复、健康标记；依据工作区 `调试记录/2026-12-26-firstboot`、`2026-12-26-display-seam`、`2026-12-26-opt4` 与 ARCHITECTURE 6.2/6.3。 |
| `earlyfix-launchd` | `file-replace` | `/System/Library/LaunchDaemons/org.raphael.earlyfix.plist` | 一次性 `RunAtLoad=true`、`KeepAlive=false`、`UserName=root`；同时由 `launchd-cache-edits` 登记进 launchd 缓存。 |
| `launchd-disabled-services` | `service-policy` (`disabled-map`) | `/private/var/db/com.apple.xpc.launchd/disabled.plist` | 仅设置已实测过的 10 个禁用项（fairplayd.H2、managedappdistributiond、MTLAssetUpgraderD、WebBookmarks.webbookmarksd、MessagesBlastDoorService、axassetsd、4 个 TTS 扩展）；`bluetoothd` 不列入；未列出的已有键原样保留。 |
| `launchd-cache-edits` | `plist-edit` | `/System/Library/xpc/launchd.plist` | 删除 wifid 的 `_LimitLoadToDeviceTree`、将 bluetoothd `BT_HCI_TRANSPORT` 设为 `H4BC:POSIX:com.raphael.bt.uart,115200`、登记 `org.raphael.earlyfix` 缓存 job 字典；依据 `2026-12-26-opt4`/`2026-12-27-bluetooth-wifi`。 |
| `wifid-launchd-edit` | `plist-edit` | `/System/Library/LaunchDaemons/com.apple.wifid.plist` | 删除 `_LimitLoadToDeviceTree`，使 wifid 开机启动。 |
| `timezone-localtime` | `symlink` | `/private/var/db/timezone/localtime -> /var/db/timezone/zoneinfo/Asia/Shanghai` | 修复默认 `US/Pacific` 导致的时区错误（`2026-12-28-system-fixes`），保持 root:wheel。 |
| `firmware-groups` | `firmware-stage` | `wifi`/`bt`/`adsp`/`gpu` 组目标 | 只引用公开 `boards/raphael/firmware.toml` 组名/目的地/权限；私有源路径与 SHA-256 仅存在本机 gitignored lock，manifest 只含目标路径/文件大小/哈希。 |

`earlyfix.sh` 行为与来源：

- 设置 `kern.sweet_surf_rowalign=2`（display/IOSurface 64 字节行对齐，
  evidence `2026-12-26-firstboot`/`2026-12-26-display-seam`）；sysctl 缺失或
  失败记录 warning 并将健康标记置 `degraded`/非零退出（失败可见）。
- 用 `find <root>/private/var/containers/{Shared,Data} -xdev -uid 4294967294
  -gid 0 -print` 查找 containermanagerd 误建条目，逐个 `chown 501:501` +
  `chmod u+rwX,go-rwx`；不改其它 owner；不递归改写非匹配项；幂等（第二次
  运行 `repaired=0`）。
- 读取 XNU 只读 sysctl `kern.raphael_boot_version` /
  `kern.raphael_kernel_sha256`（core/0006 在 PE_init_iokit 前从 `/chosen`
  读取 `boot/integrate.py` 注入的 `raphael-boot-version`/`raphael-kernel-sha256`）；
  缺失/失败/格式非法时保留 `unknown` 默认值、将 `bootinfo=error`/`status=degraded`
  记录 warning 并以非零退出（失败可见，不吞错）。
- 日志 `/private/var/tmp/raphael-earlyfix.log` 每次运行截断重写（有界），
  健康标记 `/private/var/tmp/raphael-boot-healthy` 原子重写（临时文件 + `mv`，
  失败清理临时文件并保留旧标记、非零退出），记录
  `status/boot_version/kernel_sha/time/epoch/kernel/rowalign/bootinfo/repaired/failed`；
  重复启动幂等覆盖写入不追加。
- `RAPHAEL_EARLYFIX_ROOT` 仅作主机测试 fixture 根（必须绝对路径）；设备
  启动时未设置，根为 `/`。脚本不写任何私有值。

未取证/限制：真实 Apple rootfs 上 `disabled.plist`/`launchd.plist` 当前
内容与键存在性、earlyfix 在 iOS 18 用户态的实际执行（`find`/`sysctl`/
`chown` 可用性）、`org.raphael.earlyfix` 在真实 launchd 缓存生效、以及
`BTServer` 偏好 plist（基础 rootfs 中可能不存在，`plist-edit` 不创建缺失
目标）均留待 T-M2-16 真机验证；T-M2-14 只完成 host/CI 侧的 root 读写挂载→
`/sbin/launchd` 入口证据/firstboot/健康标记衔接与 mutation 测试；未执行任何
真机安装/写操作。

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

### 设备工具对接（T-M2-15）

`tools/device overlay install|verify|rollback` 必选 `--via local --local-root <dir>` 或 `--via ssh`；install/rollback 需要 `--confirm`，`--dry-run` 只校验/计划不连接不修改。SSH 路径由 `tools/device` 将固定 bootstrap、`runtime/remote_agent.py`、`runtime/build.py`、`runtime/transaction.py` 与覆盖包打成流式 USTAR 经 stdin 送入远端（仅标准库、无 shell、不落密钥），远端 `LocalTransport("/")` 调事务引擎并把结果以 `RAPHAEL_OVERLAY_RESULT=` JSON 返回；不自动重试，超时杀进程组并提示。`remote_agent.py` 本身可独立测试。

## 测试

- `tests/test_runtime_overlay.py`：overlay schema/各 kind 正负例、ldid
  签名（fake ldid fixture）、固件 fixture 与私有值不泄漏、确定性双构建、
  路径穿越/未声明组/重复目标/未知 kind、工具链负例、`firmware.toml` 校验、
  mutation/负例。
- `tests/test_runtime_transaction.py`：内存/临时目录 transport 覆盖全部
  kind 安装、verify 逐项篡改失败、rollback 恢复、备份/应用各阶段故障自动
  回滚、包篡改/恶意 tar 路径拒绝、命令/路径注入安全、CLI 本地 transport
  与 mutation。
- `tests/test_runtime_overlay_real.py`（T-M2-13）：真实 overlay 合成固件
  fixture 双构建字节一致、五种 kind 全覆盖与目标唯一、无私有路径泄漏、
  缺 lock/缺组/篡改固件/未声明组/坏 layout/`visible=false` 负例；
  `disabled-map` 安装/verify/rollback 与篡改失败；earlyfix 脚本在合成根
  fixture 上的幂等、权限修复、健康标记、有界日志、sysctl/chown 失败路径、
  fixture root 守卫与修复 mutation 必须失败。

## 限制（非本任务范围）

- 不在真机执行 install/verify/rollback（T-M2-16）；T-M2-13 仅在合成
  root/内存 transport 上验证事务与脚本，未验证真实 Apple plist 内容/
  launchd 缓存生效。
- `service-policy` 支持 `service-dict`（label→dict 的 Disabled/Hidden）与
  `disabled-map`（label→bool 的 disabled.plist）；真实 Apple rootfs 的
  服务清单仍需 T-M2-16 结合设备取证，未取证项不改动。
- 旧备份目录按版本保留；重复安装同版本会在只读预检失败，需先回滚或使用
  新版本（后续清理/保留策略单独立项）。
- ldid 签名输出确定性依赖固定的 ldid pin；本任务测试用合成 Mach-O 与 fake
  ldid，不调用真机/真实 Apple 二进制。
