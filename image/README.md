# image/ — IPSW → 可启动稀疏 HFS+ rootfs 底包（T-M2-04 + T-M2-18）

权威架构：`docs/ARCHITECTURE.md` 6.1；ADR：`docs/adr/0006-rootfs-vm-container-build.md`。
目标：私有 Apple iOS 18.7.8 IPSW → 按 `boards/raphael/board.toml [storage]` 几何约束的
稀疏 HFS+ 根镜像 + 确定性 `manifest.json`；宿主不依赖 sudo/loop，完整组装在一次性
QEMU/KVM Linux VM（initramfs 工具链）内完成。

## 文件

| 路径 | 作用 |
| --- | --- |
| `image/layout.py` | 消费 `boards/raphael/board.toml` `[storage]`（及 `[boot]` LBA 非重叠）计算/校验根分区与稀疏 HFS+ 布局 |
| `image/build_rootfs.py` | IPSW 指纹/AEA 头校验、QEMU/KVM VM 编排、临时工作区（稀疏镜像/脚本/job/key）、guest 结果校验、宿主 `fsck.hfsplus -n`、确定性 `manifest.json`（schema v2）、原子输出与失败清理 |
| `image/aea.py` | AEA1 profile-1 解析/解密：WKMS auth data 解析、RFC 9180 HPKE P-256 解出对称密钥、AES-CTR/HMAC/SHA256 分段校验、LZFSE 解压、padding HMAC 校验；不联网、不打印密钥/PEM |
| `image/pacstrip.py` | Mach-O ARM64/ARM64e PAC 指令扫描/4 字节等长重写（`RETAA/RETAB→RET`、`BRAA/BLRAA*→BR/BLR`、`LDRAA/LDRAB→LDR/LDUR`、`PAC*/AUT*/XPAC*→NOP`、`PACGA→EOR ROR #13`；HINT 空间 PAC 指令保留 NOP；仅改写指令段并跳过 `LC_DATA_IN_CODE`） |
| `image/macho_sign.py` | 改写后的 Mach-O 用 pinned `ldid -Cadhoc` 保留原 entitlements 重签并检查 `LC_CODE_SIGNATURE` |
| `image/firstboot.py` | 最小 rootfs 初始化表（观测到的 iOS 目录权限/属主、`/tmp|/var|/etc` symlink、XNU devfs 定义的 `console/tty/null/zero` 设备节点） |
| `image/vm/Dockerfile` | 受控工具链镜像（Ubuntu 24.04 pinned digest + pinned apt 包/hfsprogs/e2fsprogs/python-cryptography/lzfse/apfs-fuse/ldid/Ubuntu 6.8.0-155 generic kernel/modules） |
| `image/vm/build_toolchain.py` | 构建工具链镜像、导出确定性 `vmlinuz` + `initramfs.cpio.zst` + `toolchain.json`；校验包版本/工具 hash 与 `pins/tooling.toml [rootfs_toolchain]` |
| `image/vm/vm_init.sh` | VM PID 1：挂 proc/sys/devtmpfs、加载 hfsplus/9p 模块、挂载 9p workspace/IPSW、运行 guest 组装并输出 `RAPHAEL_VM_OK/FAIL` |
| `image/vm/guest_assemble.py` | VM 内实际组装：校验 IPSW、解析 BuildManifest、格式化 HFS+/ext4 scratch、AEA 解密/APFS 挂载、树复制（uid/gid/mode/symlink/hardlink/device node）、PAC 重写+ldid 重签、firstboot、`vm-result.json` |
| `image/requirements-host-tests.txt` | 主机测试 pinned Python 依赖（cryptography/cffi/pycparser/lzfse，含 sha256） |
| `image/recovery/` | T-M2-02 最小 recovery 诊断载荷确定性构建（init/dropbear 源码、entitlements、Dropbear 本地补丁与 `ORIGIN.toml`、确定性 USTAR tar + `manifest.json`、`build.py`/`verify`、host tests；见 `recovery/README.md`） |

旧 T-M2-04 容器 helper（`image/container/assemble_rootfs.sh`，仅 exit 4 拒绝）已由
T-M2-18 的 QEMU/KVM 工具链取代并移除；不再保留未实现的占位路径。

## 布局事实与来源（不复制常量）

- 根分区/几何/扇区大小/文件系统全部来自 `boards/raphael/board.toml [storage]`：
  `root_partition=userdata`、`root_fs=hfsplus`、`root_lba_start/end=507904..123365370`、
  `sector_size=4096`、`root_size_bytes=503224184832`。
- `[boot]` LBA 与 `[storage].boot_size_bytes` 校验 boot/root 非重叠与大小一致。
- 稀疏镜像虚拟大小严格等于根分区字节数；不重采样/缩放分区。
- HFS+ 结构常量（`image/layout.py`）：volume header 偏移 `1024`/长度 `512`、
  alternate header `image_size-1024`（Apple TN1150）；最小卷 `512 KiB`
  （hfsprogs `mkfs.hfsplus` 实测约束）。
- firstboot 目录权限/属主来源：对 Apple iOS 18.7.8 (22H352) root APFS 的 `apfs-fuse`
  只读观测（`private/var/tmp 1777`、`private/var/root 750`、`private/var/mobile 711
  501:501`、`private/var/log 755`、`private/var/run 775 0:1`、`tmp/var/etc` symlink）；
  设备节点号来源 pinned XNU `xnu-11215.81.4` `bsd/miscfs/devfs/devfs_vfsops.c:115-130`
  与 `devfs.h:140-146`。Apple 原 rootfs 的 `/dev` 为空（devfs 在启动时挂载），
  静态节点仅在 devfs 未挂载时可用，不影响正常挂载。

## 受控 VM 工具链（T-M2-18）

- `pins/tooling.toml [rootfs_toolchain]` 锁定：Ubuntu base digest
  `ubuntu@sha256:541f4bc…`、22 个运行时 apt 包精确版本、Ubuntu kernel
  `linux-image/linux-modules/linux-modules-extra 6.8.0-155.155`（GPL-2.0-only）、
  `apfs-fuse` commit `66b86bd5…`（tarball sha256 `e78e71e8…`，GPL-2.0）、
  `lzfse` commit `e634ca58…`（tarball sha256 `ca98aa66…`，BSD-3-Clause）、
  Python `lzfse` 0.4.2.post1 sdist（sha256 `41204817…`，MIT）、
  `ldid v2.1.5-procursus8` release asset（sha256 `d7d8c8b0…`, AGPL-3.0）。
  完整安装包快照哈希与每个工具二进制哈希写入 `toolchain.json`；Docker builder
  阶段（编译 apfs-fuse / 构建 lzfse 扩展）的 apt 候选版本记录在
  `[rootfs_toolchain.builder_packages]`。
- 准备命令（需要网络构建镜像一次；如本机访问 GitHub 需代理可通过环境变量
  `https_proxy` 传入，脚本仅将其传递给 Dockerfile 内 curl，apt 直连）：
  ```sh
  python3 image/vm/build_toolchain.py build --output artifacts/toolchain/rootfs-vm
  python3 image/vm/build_toolchain.py validate --toolchain artifacts/toolchain/rootfs-vm
  # 或：./tools/build rootfs --prepare-toolchain [--vm-toolchain artifacts/toolchain/rootfs-vm]
  ```
  输出（仅 gitignored `artifacts/`）：`vmlinuz`（15,124,872 B, sha256
  `83c9ad01…`）、`initramfs.cpio.zst`（37,473,501 B, sha256 `32c29baa…`）、
  `toolchain.json`（含 docker image id、包快照、工具 hash、guest 资源上限
  `memory_mib=2048`、`scratch_bytes=17179869184`）。
- 工具链镜像/initramfs 校验失败（缺失、symlink、hash/size 不符、pin 不符）在启动
  QEMU 前失败；不会静默使用未 pin 镜像。

## 组装流程（T-M2-18）

1. 宿主 `plan_build`：校验 board layout、全部 assembler 脚本哈希、IPSW
   size/sha256/ZIP、遍历 IPSW 中 `.aea` 成员解析 AEA 头并确认唯一 https
   `com.apple.wkms.fcs-key-url`、校验工具链。`--dry-run` 不写文件、不联网、不取 key。
   `--aea-key-pem <gitignored-input>` 可提供本地 WKMS PEM；未提供时在真实构建阶段
   从 IPSW 头里的 WKMS URL 拉取（仅一次、不写入 manifest；失败不泄露密钥）。
2. 宿主 `_stage_workdir`：在输出父目录创建 gitignored 临时工作区；预创建稀疏
   `rootfs-base-<ver>.img`（503,224,184,832 B）与 `scratch.img`（16 GiB）；复制脚本到
   `scripts/`；写 0600 key PEM（如有）与 `vm-job.json`（仅相对名/哈希，无私有路径）。
3. 宿主 `QemuVmDriver`：无 shell 的确定性 argv：
   `qemu-system-x86_64 -accel kvm -m 2048 -smp 2 -display none -serial stdio
   -monitor none -no-reboot -nic none -kernel vmlinuz -initrd initramfs.cpio.zst
   -append "console=ttyS0 rdinit=/init panic=-1 quiet loglevel=3"
   -drive file=<rootfs>,if=virtio,index=0 -drive file=<scratch>,if=virtio,index=1
   -virtfs local,path=<work>,mount_tag=workspace,security_model=none,multidevs=remap
   -virtfs local,path=<ipsw-dir>,mount_tag=ipsw,security_model=none,readonly=on,multidevs=remap`。
   路径含 `:`/换行拒绝；QEMU 选项中的逗号按 QEMU 规则双写转义（真实 IPSW 目录
   `iPhone11,8-22H352` 因此可用）。无网络设备、IPSW 9p 只读；QEMU 超时杀进程组。
4. VM 内 `guest_assemble.py`：
   - 校验 IPSW size/sha256，解析 `BuildManifest.plist`（要求 `OS`、
     `Cryptex1,SystemOS`、`Cryptex1,AppOS` 路径在两份 BuildIdentity 一致且存在）；
   - 固定 guest 时钟 `2025-01-01T00:00:00Z`（避免 HFS+ 创建时间随构建墙钟变化）；
     `mkfs.hfsplus -v raphael /dev/vda` 并挂载 HFS+ rw；`mkfs.ext4` 挂载 scratch；
   - 逐组件从 ZIP 成员流式写入 scratch（`.aea` 用 `image/aea.py` 解密并逐段验证
     HMAC/SHA256/padding，`.dmg` 直接复制），检查 offset 32 的 APFS `NXSB` magic，
     计算 raw APFS size/sha256；
   - `apfs-fuse -d 1` 挂载 raw APFS（guest root，有界等待 mountpoint/root 出现），
     `image/vm/guest_assemble.py` 的 TreeCopier 按字节序排序遍历：保留目录/普通文件/符号链接/硬链接/设备节点
     的 uid/gid/mode 与 mtime，不跟随 symlink；Mach-O 文件经 `image/pacstrip.py`
     等长重写并 `image/macho_sign.py` 重新 adhoc 签名（保留 entitlements）；
   - OS → 根 `/`；SystemOS → `/private/preboot/Cryptexes/OS`；AppOS →
     `/private/preboot/Cryptexes/App`（与 `/System/Cryptexes/{OS,App}` symlink 对应）；
   - `image/firstboot.py` 应用目录权限/symlink/设备节点；
   - 写入 `vm-result.json`（组件 raw 哈希、文件/目录/symlink/hardlink/Mach-O/PAC
     统计、firstboot 计数、限制；不含时间戳/私有路径/key）并 `sync`/卸载。
5. 宿主收尾：要求 QEMU rc=0 + stdout `RAPHAEL_VM_OK`；拒绝 symlink/缺失/非法
   `vm-result.json`；按 `validate_vm_result` 校验组件顺序/格式/统计一致性/
   `aea_members` 匹配/firstboot 计划计数；检查镜像 range/size、计算 sha256、跑宿主
   `fsck.hfsplus -n`；写 manifest 并 `validate_manifest` 复核；清理临时文件（scratch/
   scripts/job/key/result）后原子替换输出目录（仅 `rootfs-base-<ver>.img` +
   `manifest.json`）。任一步失败清理工作区（含 key）、保留旧输出、不发布半成品；
   错误信息替换私有绝对路径。

## manifest.json（schema_version = 2）

- `kind = "raphael-rootfs-base"`、`version`、`commit`、`time_policy`（确定性：无墙钟、
  排序 JSON、不含私有绝对路径/key）。
- `inputs`: `board {path,sha256}` + `scripts`（按 path 排序的 7 个 assembler 脚本
  `aea.py`/`layout.py`/`firstboot.py`/`guest_assemble.py`/`macho_sign.py`/
  `build_rootfs.py`/`pacstrip.py` 的 path+sha256）。
- `ipsw`: `{size, sha256, format:"zip", aea_members}`；`ipsw_build`:
  `{product_version, product_build, product_type}`（来自 guest 解析 BuildManifest）。
- `layout`: 同 T-M2-04 布局字段。
- `vm`: `{engine, engine_version, accel:"kvm", toolchain:{name,tag,kernel_version,
  kernel_sha256,initramfs_sha256,toolchain_json_sha256}}`。
- `tools`: `{build_rootfs:2, python, platform, fsck_hfsplus, guest:{kernel_version,
  apfs_fuse_commit, lzfse_commit, ldid_sha256, ldid_banner, initramfs_sha256,
  vmlinuz_sha256, docker_image_id}}`。
- `assembly`: `{components:[{component, member, source_format, raw_size, raw_sha256,
  aea?{...}, stats{files,directories,symlinks,special_files,hardlinks,bytes_written,
  macho_files,macho_modified,macho_resigned,macho_kexts_preserved,pac_rewritten{},
  pac_hint_space_untouched}}],
  firstboot:{entries,directories,symlinks,device_nodes,created,checked},
  limitations:{xattrs_preserved:false, hardlinks_preserved:true,
  kext_binaries_preserved:true}}`。
- `image`: `{filename, size, sha256, sparse:true}`。
- `cache_key`：对 `{schema_version, kind, version, inputs, ipsw, ipsw_build, layout,
  vm, guest_tools}` 规范化 JSON 的 sha256（校验器重算防止篡改）。
`validate_manifest` 严格校验字段集合/类型/关系/统计一致性/cache_key，并可选核对镜像
大小与 sha256（拒绝 symlink/缺失文件）。

## 命令

```sh
./tools/build rootfs --check-layout                 # CI 运行，纯板级布局校验
./tools/build rootfs --prepare-toolchain            # 构建/校验 pinned VM 工具链（网络）
./tools/build rootfs --dry-run --ipsw <private.ipsw> \
  [--expected-sha256 <hex>] [--expected-size <bytes>] [--json]
./tools/build rootfs --ipsw <private.ipsw> --output artifacts/rootfs/0.1.0 \
  [--aea-key-pem inputs/.../wkms.pem] [--timeout 14400] [--git-commit <40hex>]
./tools/build rootfs --validate-manifest artifacts/rootfs/0.1.0/manifest.json \
  --image artifacts/rootfs/0.1.0/rootfs-base-0.1.0.img
# 等价直接入口：python3 image/build_rootfs.py build|validate-manifest ...
```

## 已知限制/未验证项（T-M2-18）

- APFS xattr（含 FUSE 解压视图里的 `com.apple.decmpfs`/`ResourceFork`）不复制到
  HFS+；文件内容已由 apfs-fuse 解压。manifest 显式记录 `xattrs_preserved=false`。
- `FJCVTZS` 等非 PAC 的 ARMv8.3 指令未重写（SM8150 不支持）；若用户态/WebKit 执行
  到相关路径需后续内核模拟或专门处理。PAC 重写只覆盖非 NOP-space 指令，HINT 空间
  PAC 指令保留（在 ARMv8.2 上为 NOP）；真实二进制中重写计数见 manifest。
- MH_KEXT_BUNDLE（11 个 `System/Library/Extensions` kext 及 cryptex 中同类文件）因
  pinned `ldid v2.1.5-procursus8` 报 `Unsupported Mach-O type` 无法重签，保持原
  Apple 签名/PAC 字节不变（`macho_kexts_preserved`），当前自研内核不加载 Apple 平台
  kext；后续如需加载/执行这些 kext 需替换可签名工具或专门方案。Metal `.metallib`
  （filetype 2 / CPU type 0x1000013 / fat）不含待重写指令，保持原样。
- 改写后的二进制使用 `ldid -Cadhoc` 重签，原 entitlements XML 保留；原平台二进制
  标志/AMFI/代码签名强制策略与 CSPR 行为未在真机验证；PAC 重写后的用户态行为在
  真机 M2 启动阶段验证。
- 首启做最小目录/设备节点/symlink 初始化，并校验 pinned XNU
  `bsdinit_task()`→`load_init_program()` 的 `/sbin/launchd` 入口可执行
  （`image/firstboot.py:verify_boot_prerequisites`，root 内解析 symlink）与
  `/private/var/tmp` 1777 健康标记目录；缺失/非可执行/越界 symlink/权限不符在
  镜像组装阶段明确失败，不会发布缺入口的 rootfs（T-M2-14，host 测试覆盖）。
  launchd 真正执行、earlyfix/健康标记/容器权限修复归 `runtime/`（T-M2-13）与
  T-M2-16 真机验证；health marker 的 boot_version/kernel_sha 来源为
  `boot/integrate.py` 写入 `/chosen` 的属性与 XNU core/0006 只读 sysctl。
- 真实镜像未在真机挂载验证；`rootfs.yml` 私有 CI 流程仍未接入。
- 真实 sparse 镜像（2026-12-29 本机 smoke，Apple iOS 18.7.8 iPhone11,8 22H352）：
  虚拟大小 503,224,184,832 B（468.66 GiB），实际占用 36,238,424 × 512 B
  ≈ 17.28 GiB（`du -sh` 18 GiB）；工具链 51 MiB；构建临时 workdir 峰值约 29 GiB
  （rootfs 镜像 18 GiB + scratch 12 GiB）。guest 组装 456.3 s（OS AEA 解密+APFS
  提取 174.0 s、OS 复制/PAC 改写/ldid 重签 329.7 s；SystemOS 78.9 s；AppOS 0.7 s），
  宿主校验（503 GB 稀疏镜像 sha256 + `fsck.hfsplus -n` 3.6 s）与总耗时约 17 min。
  `rootfs-base-0.1.0.img` sha256
  `eaac21255d4eba82428eddd78fac6d7c4662c128f3a07d139a694cfba4f6e65a`，
  `manifest.json` sha256
  `5ad7f33ee412cd1e1d995208abf803a8f9691d8b248701b825acaa15f95f4690`；
  3 个组件累计 213,670 files / 207,832 dirs（OS 210,495/206,851、
  SystemOS 2,071/831、AppOS 1,104/150）、3,134 Mach-O（2,988 改写并重签、11 kext
  原样保留）、8,435,808 条 PAC 指令改写、3,057,489 条 HINT 空间保留；firstboot
  created=4/checked=11；iOS 构建元数据 18.7.8 (22H352) iPhone11,8；`fsck.hfsplus -n`
  OK；证据 `调试记录/2026-12-29-tm2-18-rootfs/`。
- 幂等/确定性：host tests 用 synthetic fixture/fake QEMU 验证双构建字节一致；真实
  构建固定 guest 时钟后仍依赖 hfsprogs/内核 HFS+ 写入顺序与 APFS 源数据，未对两份
  完整真镜像做逐字节比较（会记录镜像 sha256）。
