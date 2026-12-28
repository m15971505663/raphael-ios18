# 主机与 CI 环境准备

> 更新时间：2026-12-28
> 主机：Ubuntu 24.04，x86_64，24 核 / 15 GiB RAM / 可用磁盘约 349 GiB
> 检查入口：`./tools/preflight`

## 1. 本机工具状态

| 工具/能力 | 状态 | 说明 |
| --- | --- | --- |
| Python 3.12 | ✅ | 系统 `/usr/bin/python3`；`tomllib`、`lzfse` 模块可用 |
| clang/gcc/ld.lld | ✅ | 主机 C/C++ 测试与辅助构建 |
| git / gh | ✅ | `gh` 已登录 `m15971505663`，token 已含 `workflow` scope |
| fastboot / adb | ✅ | platform-tools 37.0.3；设备当前未连接 |
| mtools（mcopy 等） | ✅ | 操作 FAT 镜像/提取本机 `bluetooth.img` 内固件 |
| lzfse / zstd / unzip / 7z | ✅ | Apple 固件解压、镜像/压缩处理 |
| hfsprogs（`mkfs.hfsplus` / `fsck.hfsplus`） | ✅ | 已安装（`/usr/sbin/`）；`hfsplus` 用户态工具实测 `hpmount` 对普通镜像文件挂起，**不依赖**，rootfs 组装走 VM 路线 |
| ldid | ✅ | 上游 ProcursusTeam/ldid `v2.1.5-procursus8` Linux x86_64，安装到 `~/.local/bin/ldid`；SHA256 `d7d8c8b0…` |
| Docker | ✅ | daemon 29.1.3 可用（用户 zengfan 在 docker 组），`ubuntu:24.04` 容器已测试 |
| KVM | ✅ | `/dev/kvm` 当前用户可读写（ACL）；`qemu-system-x86_64 -accel kvm` 实测可启动 |
| QEMU | ✅ | 8.2.2（`qemu-system-x86_64`、`qemu-img`、`qemu-nbd`） |
| GitHub 代理 | ✅ | 直连 GitHub 超时；使用本地 clash `http://127.0.0.1:7897`（push/fetch 可加 `https_proxy`） |

## 2. 本机工具安装记录（无 sudo）

```sh
# ldid (upstream release)
curl -fsSL -x http://127.0.0.1:7897 \
  -o /tmp/ldid_linux_x86_64 \
  https://github.com/ProcursusTeam/ldid/releases/download/v2.1.5-procursus8/ldid_linux_x86_64
install -m 0755 /tmp/ldid_linux_x86_64 ~/.local/bin/ldid

# hfsprogs 已由系统提供；如需用户态 hfsplus 工具，可 apt-get download hfsplus libhfsp0t64 解包到 ~/.local（本机不作为依赖）
```

> `ldid` 版本/pin 应写入 `pins/tooling.toml`（M0 待办），发布记录记录 SHA256。

## 3. Rootfs 构建环境策略

- **不在宿主直接 loop mount/写 HFS+，不要求 sudo**。
- 采用**一次性的 Ubuntu 24.04 VM/容器**（QEMU/KVM 或项目内 Docker 容器）完成：
  - IPSW 解包/去 PAC/组装 rootfs；
  - 在镜像内使用内核 HFS+ 驱动或 `hfsprogs`；
  - 产物通过 bind/9p/卷共享写出到 `artifacts/`。
- 已验证：Docker 容器可运行；QEMU KVM 可启动（`/dev/kvm` 读写正常）；宿主 `mkfs.hfsplus`/`fsck.hfsplus` 可用于快速校验。
- 后续 `image/build_rootfs.py` 按此实现，CI `rootfs.yml` 使用 Ubuntu runner 上同类容器/VM 流程。

## 4. CI（GitHub Actions）

- 仓库：`m15971505663/raphael-ios18`（私有）。
- Actions：已启用；默认 `GITHUB_TOKEN` 权限 `read`。
- Workflows：
  - `host.yml`：Ubuntu 24.04，push/PR 运行 `./tools/check`（静态检查 + 当前 139 项主机测试）与 `./tools/build drivers`、`./tools/build runtime` 骨架构建。
  - macOS 工具链探测（临时 `macos-probe`，run 52214468734；已记录后移除 workflow）：`macos-15-intel` 可用，runner image `macos-15` 20261215.0925.1 → **macOS 15.8.3 (24H241)**、**Xcode 16.4 (16F6)**、Apple clang 17.0.0、Python 3.14.7、15 GiB RAM / 4 vCPU、根卷可用约 104 GiB。`kernel.yml` 固定使用 `macos-15-intel`；xnu-11215.81.4 构建按 pins/xnu.toml 选用 runner 上的 **Xcode 16.2 (16C5032a)** 作为 era-matched 工具链（RELEASE VMAPPLE，run 52243104410 成功；DEVELOPMENT 的 UBSan verifier 需后续单独处理）。
  - `kernel.yml`（T-M0-08 / T-M1-02）：push 修改 pins/xnu、kernel/patches、kernel/module_contract.py、kernel/ci_modules.py、kernel/manifest.py、kernel/subsystems/**、drivers/**、boards/raphael/modules.toml、boards/profiles/**、tools/build 或 workflow 时触发，也可手动 `workflow_dispatch`；运行 driver 主机测试、按 `modules.toml` + `module.json` 通用编译/链接启用模块，产出 `kernel-macho` artifact（`kernel.macho` + `kernel-manifest.json`）。
  - `rootfs.yml` / `release.yml`：待 `image/`、`release` 工具落地后接入；Apple 文件/私有固件只放本地或私有 runner 缓存/secret，不入 artifact 公开分发。
- 推送注意：当前环境直连 GitHub 超时，`git push` 需要 `https_proxy=http://127.0.0.1:7897`；`gh`/Actions 调用正常。

## 5. 设备侧（延后）

- 设备当前未连接；连接后补做：只读 preflight（电量/解锁/当前 boot 与 rootfs sha/回退镜像）、补齐 `boards/raphael/device.lock.toml` 的 `wifi_mac`、记录现场状态到 `inputs/`。
- 该步骤不阻塞 M0 主机/CI 开发，进入 M1 真机验证前完成。
