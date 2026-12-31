# T-M1-PRE-01 — 设备只读基线与 `device.lock.toml` 补全

- **状态**：done（验收 commit `bf254e9`）
- **依赖**：无（设备连接 + 用户确认只读采集）
- **目标**：连接设备后补齐只读基线：电量/解锁状态/当前 boot 与 rootfs 哈希/回退镜像记录/关键分区备份引用；按现有工具补齐 `boards/raphael/device.lock.toml`（只写本机 gitignored，不打印/入库真实 MAC/序列号）；归档到 `调试记录/<日期>-device-baseline/`。
- **红线**：只读采集，不 flash/erase/format；实际工具入口待 `tools/device` 落地前可用明确命令，但不得写手机闪存。
- **验收**：
  - [x] 基线记录/证据路径：`调试记录/2026-12-28-device-baseline/`、`inputs/device/baseline-2026-12-28.json`、`artifacts/boots/index.json`（current + 3 回退镜像）。
  - [x] `boards/raphael/device.lock.toml` 补齐 `wifi_mac` 与 `[baseline]`（gitignored，0600，不打印/入库）。
  - [x] `./tools/inputs` 65 entries 通过、`./tools/check` 通过；真机 `tools/device state/ssh/preflight` 只读验证通过（`usb-ssh`/`fastboot`/`ok=true`）；未写闪存。
- **证据**：commit `bf254e9`；`调试记录/2026-12-28-device-baseline/{README.md,commands.txt,evidence.json,logs/}`、`inputs/device/getvar-all-20261228-194850.txt`（0600 gitignored，含序列号不打印/不入库）。
