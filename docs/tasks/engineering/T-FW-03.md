# T-FW-03 — ram-boot 早期真机观测正式收编（--observe）

- **状态**：done（实现分支提交 `f09e195bb7cfe71ae0f3f3765dedc70ba7509c55` 已经主控合并入 `main`）
- **依赖**：T-FW-02
- **目标**：把早期 bring-up 观测从 `/tmp` 一次性脚本收编为 `tools/device ram-boot --observe` 官方闭环，统一产出符合 `tools/evidence` schema 的证据，并区分工具退出码与观测 verdict。
- **证据**：实现 commit `f09e195`（merge 入 `main`）；新增 `tools/lib/early_observe.py` 与 `tests/test_device_observe.py`（14 项测试 + 4 项故障注入可失败验证）；合并后全量门禁与 `tools/evidence --check` 通过。
- **未测/遗留**：真机 L5 观测待 `T-M1-16` retry-10 择机执行（须用户先将手机从玫瑰 halt 恢复 fastboot 并授权单次 RAM-only 启动）。默认 `--evidence-dir` 由主控在收口对齐到工作区 `<root-parent>/调试记录`，与 `tools/evidence` 一致。

---

## T-FW-03：`tools/device ram-boot --observe` 早期真机观测正式收编

- 分支：`feat/T-FW-03`（独立 worktree 执行）
- 状态：已完成代码与主机门禁验证；**未对真机做验证**（真机验证留给主控在 retry-10 择机执行）

## 1. 任务说明与动机

M1 retry-1～9 期间，早期内核是否发出 UDP 日志、USB 是否从 fastboot（`18d1:d00d`）重枚举为 CDC ECM（`0525:a4a1` / `1209:0001`）、主机网卡是否出现新接口，都靠临时脚本在 `/tmp` 手写采集，存在临时子进程不收尾、证据格式不统一、可能夹带序列号/原始包隐私数据等问题。

本任务把这些观测正式收编进 `./tools/device ram-boot --observe`，复用 `cmd_ram_boot` 已验证的镜像校验、rollback index 读取、`fastboot devices` 预检、`fastboot boot` 执行与序列号/MAC 脱敏，并产出可直接被 `tools/evidence` 消费的 `evidence.json`。

## 2. 实现摘要

### 改动文件（严格白名单内）

- `tools/lib/early_observe.py`（新增）：纯观测逻辑主体（无 IOKit/真机依赖，sysfs 根目录可注入）。
- `tools/device`（修改）：`ram-boot` 新增 `--observe`、`--evidence-dir`、`--topic`、`--udp-bind`、`--udp-port`、`--camera`、`--expect`、`--strict`、`--task-id`；观测生命周期接入 `cmd_ram_boot`。
- `tests/test_device_observe.py`（新增）：14 项主机测试（fake `fastboot`/fake `ffmpeg`、假 sysfs 目录、loopback 临时 UDP 端口、每测试独立设备锁文件）。
- `docs/tasks/engineering/T-FW-03.md`（本文件）。

### 关键设计点

1. **不嵌套设备锁**：外层 `tools/device main()` 已因 `ram-boot` 持有全局排他文件锁，观测代码完全不调用 `file_lock`；测试用第二把锁尝试竞争验证了观测期间外层锁始终被持有且不自死锁。
2. **默认行为 100% 兼容**：不传 `--observe` 时不创建观测器、不写 `observation` 字段、不查 `ffmpeg`、退出码与输出保持原样（测试断言原 19 个 JSON 键集合精确相等）。
3. **参数校验在触机前完成**：`--observe` 必须有限且 >0；`--topic` 匹配 `^[a-z0-9][a-z0-9-]*$`；`--udp-port` 整数 1..65535；`--task-id` 若给出必须匹配 `^T-[A-Z0-9]+(?:-[A-Z0-9]+)*$`；`--evidence-dir` 或 `--camera` 单独使用（未带 `--observe`）报 `EXIT_USAGE`（rc=2），且不调用 `fastboot devices` / `fastboot boot`。
4. **证据目录命名一致性**：`--evidence-dir` 的 basename 若已匹配 `<YYYY-MM-DD>-<topic>`（且日期为合法 ISO 日期）则直接使用该目录，并以 basename 中的 date/topic 为准；否则在其下创建 `<UTC日期>-<topic>`（默认 topic `m1-ram-observe`）。因此 `evidence.json` 的 `date`、`topic` 与目录名 `<date>-<topic>` 恒等。
5. **观测起点与窗口**：`start()` 在 `fastboot` 预检/`fastboot boot` 之前绑定 UDP socket（`SO_REUSEADDR`、0.2s 有界读超时 reader 线程）、快照基线 USB VID:PID 集合与 `/sys/class/net` 接口名集合（纯读目录，绝不调用 `nmcli`/`ip` 改配置），并记录 `t0_monotonic`。`fastboot boot` 返回后，若 `result["ok"]` 为真则继续完整观测 `--observe` 秒；若失败则只观测有界尾部窗口 `min(1.0, observe)` 秒（避免失败启动空等整段时长），`verdict="fail"`、`boot_stage_reached="fastboot-failed"`、保留原非零退出码，同时照常落盘证据。事件 `t_s` 均相对 `t0` 计算（3 位小数）。
6. **期望判据（`--expect`）**：`udp`（`packet_count > 0`）、`usb-ecm`（观测到 `0525:a4a1` 或 `1209:0001`）、`boot-okay`（fastboot OKAY）、`none`（fastboot OKAY）；`result["ok"]` 为假一律 `"fail"`。默认非 `--strict` 时，`fastboot boot` 成功而观测判据未满足（`verdict="fail"`）返回 `EXIT_OK=0`（工具正常跑完、假设被证伪）；加 `--strict` 时 `verdict != "pass"` 返回 `EXIT_FAIL=1`。
7. **摄像头默认关闭**：不传 `--camera` 绝不查询或启动 `ffmpeg`。传入时经 `shutil.which("ffmpeg")` 查找；缺失则记 `camera_available: false` 与 `warnings` 且不伪造帧；存在则以 `min(observe, 30)` 秒、30fps 录 `seq-%04d.jpg`，并在 `finally` 中 `terminate`（超时 `kill`）+ `wait` 回收并关闭 stderr 文件句柄。
8. **隐私脱敏与落盘内容**：
   - `evidence.json`：`schema_version=1`、`date`、`topic`、`verdict`（仅 pass/fail）、`readonly: true`、`device_writes: false`、`device_flash_writes: false`、`flash_written: false`、可选 `task`（仅在传 `--task-id` 时写入）、`observation`（计数/事件摘要、VID:PID 集合、接口名集合、镜像摘要计数等，无原始包/序列号/MAC）、`warnings`。
   - `timeline.jsonl`：`observe_start`、`usb_state`（增删 VID:PID 与 fastboot 在场标记）、`net_ifaces`（接口名增删）、`udp_first_packet`、`udp_count`（约每秒累计包数）、`camera_start`/`camera_skipped`/`camera_end`、`observation_end`。
   - `logs/udp-5140.log`：仅记录 `<t_s> bytes=<n>` 元信息摘要与说明头（原始包可能含 SSID/MAC/序列号，刻意不落盘，文件头已注明）。
   - `commands.txt`：命令模板（`<image-name>` 占位/文件名）与镜像 sha256，不含绝对私有路径、序列号或 fastboot 原始输出。
   - 文件均 `0600` 写入；UDP socket 在 `finally` 关闭、reader 线程 `join(timeout=5)`；所有写路径异常经 `DeviceError` 汇报且不影响资源回收。

## 3. 验证命令与结果

### 3.1 目标测试与既有设备测试

```sh
python3 -m unittest discover -s tests -p 'test_device_observe.py' -v
# Ran 14 tests in ~11.7s — OK

python3 -m unittest discover -s tests -p 'test_device_*.py'
# Ran 65 tests in ~23.2s — OK（含 test_device_observe / tool / ops / lock）
```

### 3.2 测试可失败性（临时故障注入，随后恢复原文件并校验 sha256 不变）

| 注入的缺陷 | 触发变红的测试 | 结果 |
| --- | --- | --- |
| `compute_verdict` 把 `udp` 判据改成恒 `pass`（忽略包数） | `test_zero_udp_non_strict_passes_tool_fails_verdict_strict_fails_rc` | rc=1，`FAILED (failures=1)` |
| `EarlyObserver.close_resources` 直接早退（泄漏 UDP socket 与 reader 线程） | `test_same_port_reuse_and_exception_cleanup_no_thread_or_socket_leak` | rc=1，`AssertionError: Lists differ: [<Thread(early-observe-udp...)>] != []` |
| 在 `observer.start()` 前嵌套再获取一次设备文件锁 | `test_outer_device_lock_held_while_observe_runs_and_no_self_deadlock` | rc=1（内层 `LockBusyError` 争用冲突，测试如期捕获失败） |
| `fastboot_output` 使用未脱敏原始输出覆盖 | `test_udp_pass_cli_redaction_files_and_evidence_contract` | rc=1（序列号泄漏断言失败） |

另：仅去掉 reader 循环的 `_stop` 检查或仅去掉 `sock.close()` 单个条件时测试仍为绿，原因是 reader 循环同时具备 `_stop` 事件、`self._sock is None` 与 `OSError` 三重退出条件，体现了收尾路径的冗余健壮性；而完整跳过资源回收（上述第 2 行注入）会被测试稳定抓出。

### 3.3 全量门禁

```sh
# 先 git add 上述 4 个白名单文件（tools/check 用 git ls-files 枚举文件）
./tools/check -j 4
# PASS test_device_observe: 14 tests (11.23s)
# check tests: OK (802 tests across 64 modules, jobs=4, 68.748s)
# check: OK
```

- 静态门禁（禁词、私有后缀、密钥模式、无 legacy 仓引用）全部通过；`tools/device` 源码与 `ram-boot --help` 均不含 `test_device_tool.py` 禁止的子串或 6 段 MAC 正则。
- `git status --short` 仅包含 `M tools/device`、`A tools/lib/early_observe.py`、`A tests/test_device_observe.py`、`A docs/tasks/engineering/T-FW-03.md`，无越界改动。

## 4. 未做真机验证的声明与主控合并注意事项

- 本任务严格未接触真机、摄像头 `/dev/video0`（所有 `--camera` 测试均 mock `shutil.which` 或使用 `exec sleep 60` 的假 `ffmpeg` 脚本）、固定 UDP 5140 端口与网络配置。真机 `--observe` 冒烟（例如 `ram-boot --observe 30 --evidence-dir 调试记录 --topic m1-retry10 --expect udp --task-id T-M1-16`）留给主控在 retry-10 择机执行。
- `tools/evidence` 的 `scan_evidence_dir` 当前返回 `(items, errors)` 元组；测试中兼容了解包 tuple 或 dict 两种返回形态，`evidence.json` 的字段契约对当前 `tools/evidence` 零 error。
- 合并到 `main` 后建议在主仓再跑一次 `./tools/check`（因为 `tools/check` 通过 `git ls-files` 枚举文件，提交前务必先 `git add`）。
