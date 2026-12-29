# ADR-0008: 分支策略、CI 与私有输入

- 状态：已采纳（2026-12-28）
- 对应：`docs/ARCHITECTURE.md` ADR-017/018

## 决策

- **分支**：`main` + 短生命周期特性分支；小步直接提交 `main`，提交前 `./tools/check` 必须通过；不设长期 `dev` 分支，不做 GitHub 分支保护。
- **Git 身份**：本仓 local 配置 `m15971505663 <67529427+m15971505663@users.noreply.github.com>`。
- **远端**：公开仓 `m15971505663/raphael-ios18`（2026-12-29 由私有改公开；公开仓标准 GitHub-hosted runner 免费，避免私有仓 macOS 10× 分钟额度耗尽），`origin/main`；推送需 `gh` workflow scope（已授权）。
- **CI**：`host.yml` 在 Ubuntu 24.04 运行 `./tools/check`；`macos-15-intel` 已验证可用于后续 `kernel.yml`（recorded runner image/Xcode）；rootfs/release workflows 待对应工具落地。
- **私有输入**：全部放 `inputs/`（gitignored），校验入口 `./tools/inputs`，lock 文件 `boards/raphael/{firmware,device}.lock.toml`（gitignored）；`tools/check` 拒绝其进入 git。
- **主机环境**：`./tools/preflight` 校验 ldid/hfsprogs/mtools/QEMU/KVM/Docker/磁盘等，详见 `docs/HOST-SETUP.md`。

## 后果

- 所有提交以 `tools/check` 为最低门禁；CI 失败阻塞 main。
- 私有数据与公开仓库隔离；发布/CI 产物不得包含 Apple/固件/密钥。
