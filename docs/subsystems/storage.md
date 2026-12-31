# storage 子系统

> 状态与构建/启动参数真相：`kernel/subsystems/storage/manifest.toml`（当前 `status = "porting"`）；汇总状态表由 `docs/SUBSYSTEMS.md` 的生成块给出。

## 职责、依赖与下一步（自原 `docs/SUBSYSTEMS.md` 总表迁移）

- **状态（原总表）**：porting
- **关键模块/职责**：UFS 读写/flush/durability 核心+真机后端+XNU HFS+ 绑定 `soc/sm8150/ufs`（board.toml 几何/控制器配置/`write_whitelist=["userdata"]` 校验、UFSHCI/QMP UFS PHY/reset/DMA 读写与 SYNCHRONIZE CACHE 后端、默认写锁+显式 root 白名单解锁/描述符边界校验/flush 错误传播、可移植 root 只读/读写挂载与 512 B 对齐 RMW 字节写/扇区缓存/失败回滚、`ml_io_map`/`IOMallocContiguous`/`flush_dcache64` XNU 胶水、内置 Apple OSS HFS+ `RAPHAEL_HFS` 与 bdevsw/`vfs_mountroot()` 读写挂载/`DKIOCSYNCHRONIZE` 绑定、无 trim/journal/修复）；T-M1-25 只读 API/行为保持
- **依赖**：platform
- **已归档证据**：主机测试：`soc/sm8150/ufs`（`sm8150_ufs_host`/`sm8150_ufs_backend_host`/`sm8150_ufs_xnu_glue_host` + `tests/test_ufs_driver.py`/`tests/test_storage_glue.py`，含默认锁/白名单/描述符/解锁/flush/命令字段/RMW/mount 回滚 mutation 与 setup-hook 合成 tar 测试）；`./tools/xnu-tree verify`（6 patches，tree `a3b78563…`）；本地 aarch64-none-elf UFS 对象/符号/新旧 marker 通过；T-M1-25 host/kernel CI `52456949886`/`52456949721` 保留；T-M2-05 host CI `52527016764`/kernel CI `52527016793` 成功（`kernel.macho` sha256 `f679a357…`，`sm8150_ufs` 4 源对象、marker `raphael-ios18-sm8150-ufs-rw-module` 命中，6 patches `patch_tree_sha256=e7b0bde2…`，manifest validate OK）；无真机读写/flush/挂载证据
- **下一步**：T-M2-16：真机验证 UFS WRITE(10)/SYNCHRONIZE CACHE、HFS+ 读写根卷与 flush/durability；T-M2-14/18 使用读写根卷/rootfs

## 跨模块与里程碑进展记录

- 相关里程碑任务卡索引见 [`docs/TASKS.md`](../TASKS.md) 与 `docs/tasks/`；涉及本领域的 T-M1/T-M2 详细实现说明与 RAM 重试记录原样归档在 [`history-notes.md`](history-notes.md)（可用 `storage` 或相关任务 ID 检索），完整历史状态见 [`docs/archive/status-2026-12.md`](../archive/status-2026-12.md)。

## 原总表行原文

```text
| `storage` | porting | UFS 读写/flush/durability 核心+真机后端+XNU HFS+ 绑定 `soc/sm8150/ufs`（board.toml 几何/控制器配置/`write_whitelist=["userdata"]` 校验、UFSHCI/QMP UFS PHY/reset/DMA 读写与 SYNCHRONIZE CACHE 后端、默认写锁+显式 root 白名单解锁/描述符边界校验/flush 错误传播、可移植 root 只读/读写挂载与 512 B 对齐 RMW 字节写/扇区缓存/失败回滚、`ml_io_map`/`IOMallocContiguous`/`flush_dcache64` XNU 胶水、内置 Apple OSS HFS+ `RAPHAEL_HFS` 与 bdevsw/`vfs_mountroot()` 读写挂载/`DKIOCSYNCHRONIZE` 绑定、无 trim/journal/修复）；T-M1-25 只读 API/行为保持 | platform | 主机测试：`soc/sm8150/ufs`（`sm8150_ufs_host`/`sm8150_ufs_backend_host`/`sm8150_ufs_xnu_glue_host` + `tests/test_ufs_driver.py`/`tests/test_storage_glue.py`，含默认锁/白名单/描述符/解锁/flush/命令字段/RMW/mount 回滚 mutation 与 setup-hook 合成 tar 测试）；`./tools/xnu-tree verify`（6 patches，tree `a3b78563…`）；本地 aarch64-none-elf UFS 对象/符号/新旧 marker 通过；T-M1-25 host/kernel CI `52456949886`/`52456949721` 保留；T-M2-05 host CI `52527016764`/kernel CI `52527016793` 成功（`kernel.macho` sha256 `f679a357…`，`sm8150_ufs` 4 源对象、marker `raphael-ios18-sm8150-ufs-rw-module` 命中，6 patches `patch_tree_sha256=e7b0bde2…`，manifest validate OK）；无真机读写/flush/挂载证据 | T-M2-16：真机验证 UFS WRITE(10)/SYNCHRONIZE CACHE、HFS+ 读写根卷与 flush/durability；T-M2-14/18 使用读写根卷/rootfs |
```
