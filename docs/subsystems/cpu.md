# cpu 子系统

> 状态与构建/启动参数真相：`kernel/subsystems/cpu/manifest.toml`（当前 `status = "porting"`）；汇总状态表由 `docs/SUBSYSTEMS.md` 的生成块给出。

## 职责、依赖与下一步（自原 `docs/SUBSYSTEMS.md` 总表迁移）

- **状态（原总表）**：porting
- **关键模块/职责**：SM8150/raphael PSCI 8 核 bring-up 与拓扑：可移植模块 `soc/sm8150/cpu`（PSCI_VERSION/CPU_ON/AFFINITY_INFO/SYSTEM_OFF/SYSTEM_RESET 封装、8 核 MPIDR/容量/频域映射、cores 1..7 启动序列/非法核号与参数校验、经 `clock-rpmh` 启用 CPUSS 三时钟、`platform` trigger 适配器）；T-M1-24 真机后端：SMC conduit（arm64 `smc #0`，x0..x3 参数/x4..x7=0/x0 返回）与 platform trigger 绑定；T-M2-09 `qcom,cpufreq-hw` OSM 硬件 DVFS 可移植核心（`sm8150_cpu_dvfs_*`：DT OPP 表校验/选频、LUT 解码/读取/结束标记/turbo boost、OPP 交叉校验、域 probe、perf_state 读写与 per-core DCVS）
- **依赖**：platform
- **已归档证据**：主机测试：`soc/sm8150/cpu`（`sm8150_cpu_host`/`sm8150_cpu_backend_host`/`sm8150_cpu_dvfs_host` + `tests/test_cpu_driver.py` 14 项含 6 个 mutation 验收 `61e2f94`、`tests/test_cpu_dvfs.py` 30 项含 18 个 mutation 实现完成待主控验收）；`board.toml [cpu.dvfs]` 来源化 3 频域/55 OPP/LUT 寄存器事实（pinned mainline `qcom-cpufreq-hw.c`/`osm-l3.c`/`sm8150.dtsi`），pins 新增 4 条 mainline 路径并 HTTP 200 核验；`tests/test_kernel_boot_glue.py` 含 aarch64 `smc #0` 汇编校验/mutation；本地 aarch64-none-elf 对象/符号/marker 通过；kernel CI run `52298523161`/`52438770108` 成功（`kernel.macho` sha256 `8d007ab2…`/`9083dda5…`，9 个模块 marker 全部命中）；尚无真机 PSCI/8 核/DVFS 证据
- **下一步**：T-M1-16：真机验证 SMC conduit/PSCI 版本与 8 核 bring-up；T-M2-16/后续：DVFS MMIO/时钟胶水与真机 LUT 行/boost/逐 OPP 电压/GPLL0 rate/DCVS 状态验证（LMH/温控/OSM-L3/RPMh 依赖后续）

## 跨模块与里程碑进展记录

- 相关里程碑任务卡索引见 [`docs/TASKS.md`](../TASKS.md) 与 `docs/tasks/`；涉及本领域的 T-M1/T-M2 详细实现说明与 RAM 重试记录原样归档在 [`history-notes.md`](history-notes.md)（可用 `cpu` 或相关任务 ID 检索），完整历史状态见 [`docs/archive/status-2026-12.md`](../archive/status-2026-12.md)。

## 原总表行原文

```text
| `cpu` | porting | SM8150/raphael PSCI 8 核 bring-up 与拓扑：可移植模块 `soc/sm8150/cpu`（PSCI_VERSION/CPU_ON/AFFINITY_INFO/SYSTEM_OFF/SYSTEM_RESET 封装、8 核 MPIDR/容量/频域映射、cores 1..7 启动序列/非法核号与参数校验、经 `clock-rpmh` 启用 CPUSS 三时钟、`platform` trigger 适配器）；T-M1-24 真机后端：SMC conduit（arm64 `smc #0`，x0..x3 参数/x4..x7=0/x0 返回）与 platform trigger 绑定；T-M2-09 `qcom,cpufreq-hw` OSM 硬件 DVFS 可移植核心（`sm8150_cpu_dvfs_*`：DT OPP 表校验/选频、LUT 解码/读取/结束标记/turbo boost、OPP 交叉校验、域 probe、perf_state 读写与 per-core DCVS） | platform | 主机测试：`soc/sm8150/cpu`（`sm8150_cpu_host`/`sm8150_cpu_backend_host`/`sm8150_cpu_dvfs_host` + `tests/test_cpu_driver.py` 14 项含 6 个 mutation 验收 `61e2f94`、`tests/test_cpu_dvfs.py` 30 项含 18 个 mutation 实现完成待主控验收）；`board.toml [cpu.dvfs]` 来源化 3 频域/55 OPP/LUT 寄存器事实（pinned mainline `qcom-cpufreq-hw.c`/`osm-l3.c`/`sm8150.dtsi`），pins 新增 4 条 mainline 路径并 HTTP 200 核验；`tests/test_kernel_boot_glue.py` 含 aarch64 `smc #0` 汇编校验/mutation；本地 aarch64-none-elf 对象/符号/marker 通过；kernel CI run `52298523161`/`52438770108` 成功（`kernel.macho` sha256 `8d007ab2…`/`9083dda5…`，9 个模块 marker 全部命中）；尚无真机 PSCI/8 核/DVFS 证据 | T-M1-16：真机验证 SMC conduit/PSCI 版本与 8 核 bring-up；T-M2-16/后续：DVFS MMIO/时钟胶水与真机 LUT 行/boost/逐 OPP 电压/GPLL0 rate/DCVS 状态验证（LMH/温控/OSM-L3/RPMh 依赖后续） |
```
