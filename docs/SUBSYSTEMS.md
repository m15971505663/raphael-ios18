# 子系统状态

> 更新时间：2026-12-31
> 状态：`todo` 未开始 · `porting` 开发中 · `done` 已通过 RAM/持久验证 · `blocked` 有明确阻塞
> 职责与架构分层见 [`docs/ARCHITECTURE.md`](ARCHITECTURE.md) 第 5 节与各子系统详情页；任务队列与任务卡见 [`docs/TASKS.md`](TASKS.md)。
> 下方标记块内的 manifest 子系统状态与 `kernel/subsystems/*/manifest.toml` 保持一致（当前旧版 `tools/evidence --check-subsystems` 可直接核对；合并 T-FW-04 后由主控运行 `tools/evidence --write-subsystems-md` 精确刷新块内内容）。

<!-- GENERATED:SUBSYSTEMS:BEGIN -->
## Subsystems

| Subsystem | Status | Evidence | Device smoke |
| --- | --- | --- | --- |
| `core-kernel` | porting | — | — |
| `cpu` | porting | — | — |
| `display` | porting | — | — |
| `gpu` | porting | — | — |
| `platform` | porting | — | — |
| `storage` | porting | — | — |
| `touch` | porting | — | — |
| `usb` | porting | — | — |
<!-- GENERATED:SUBSYSTEMS:END -->

## 子系统详情索引（详情与历史进展已迁出本文件）

### 已建立 manifest 的子系统（8 个，当前均为 `porting`）

- [`core-kernel`](subsystems/core-kernel.md) — XNU 通用适配、外部模块链接、启动交接与早期观测；任务记录含 `T-M1-16`、`T-M2-14`。
- [`platform`](subsystems/platform.md) — SPMI/PMIC/PON/RTC、时钟/RPMh、电量计/充电与电源语义；`T-M1-10`、`T-M2-08`。
- [`cpu`](subsystems/cpu.md) — PSCI 8 核 bring-up 与 OSM DVFS；`T-M1-12`、`T-M2-09`。
- [`storage`](subsystems/storage.md) — UFS 与 HFS+ 根卷读写/只读胶水；`T-M1-13`、`T-M2-05`。
- [`usb`](subsystems/usb.md) — DWC3/CDC-ECM、UDP 5140 日志与 `ue0` ifnet 桥（ADR-0009 前置）；`T-M1-14`、`T-M2-17`。
- [`display`](subsystems/display.md) — DSI/MDP 与面板核心；`T-M2-06`。
- [`touch`](subsystems/touch.md) — GT9886 触控核心；`T-M2-07`。

### 尚未建立 manifest 的规划子系统（原 `todo` 行已完整迁移）

- [`gpu`](subsystems/gpu.md)（M3，ADR-0004）· [`wifi`](subsystems/wifi.md)（M3，ADR-0005）· [`bluetooth`](subsystems/bluetooth.md)（M3）· [`audio`](subsystems/audio.md)（M4）· [`camera`](subsystems/camera.md)（M4）· [`cellular`](subsystems/cellular.md)（M4）· [`sensors`](subsystems/sensors.md)（M4）

### 跨模块说明、工具链/Userland 与真机重试历史

- 跨模块契约、引导链/FDT/XNU 适配、runtime 覆盖集与 Userland 说明（含 Userland 工具链方案 B `T-M2-19`/`T-M2-10`、Safari `T-M2-12`、Userland 工具 `T-M2-11`、Recovery `T-M2-02`）及 `T-M1-16` retry-1～retry-10 真机观测原文，见 [`docs/subsystems/history-notes.md`](subsystems/history-notes.md)。
- 完整历史高层状态与待取证项原文见 [`docs/archive/status-2026-12.md`](archive/status-2026-12.md)；当前一屏状态见 [`docs/STATUS.md`](STATUS.md)。
