# ADR-0006: Rootfs 构建在一次性 Linux VM/容器中完成

- 状态：已采纳（2026-12-28；已在本机验证 Docker/KVM/QEMU）
- 对应：`docs/ARCHITECTURE.md` ADR-015

## 背景

HFS+ 镜像组装/挂载在宿主直接操作需要 root/loop，且旧用户态 hfsplus 工具实测对普通镜像文件挂起。参考 `onepluspad-2pro-macos` 的做法，将系统盘组装放进一次性 Linux VM。

## 决策

- 宿主不要求 sudo/loop；`image/build_rootfs.py` 在一次性 Ubuntu VM/容器内执行 IPSW 解包、根文件系统组装与 HFS+ 生成。
- 宿主使用 `mkfs.hfsplus`/`fsck.hfsplus` 做轻量校验；正式组装依赖 VM 内内核 HFS+ 或受控工具链。
- CI `rootfs.yml` 使用 Ubuntu runner 上同类容器/VM 流程；构建产物（含 Apple 文件）只在本地/私有 artifact，不入库不公开分发。
- 本机环境已验证：Docker 29.1.3 可运行容器、`/dev/kvm` 可读写、QEMU 8.2.2 KVM 可启动。

## 后果

- 无宿主 root 依赖，构建可复现、隔离更好。
- 需要维护 VM/容器镜像与输入传递（IPSW、固件、模板），首次构建需准备相应磁盘/缓存空间。
