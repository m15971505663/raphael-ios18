# platform 子系统

> 状态与构建/启动参数真相：`kernel/subsystems/platform/manifest.toml`（当前 `status = "porting"`）；汇总状态表由 `docs/SUBSYSTEMS.md` 的生成块给出。

## 职责、依赖与下一步（自原 `docs/SUBSYSTEMS.md` 总表迁移）

- **状态（原总表）**：porting
- **关键模块/职责**：SM8150 时钟/RPMh/SPMI/TLMM、PON/按键/RTC/电量计/充电、重启/关机语义；可移植策略 `protocol/power-policy`、最小驱动 `soc/sm8150/platform`（SPMI/PMIC/PON/RTC、`platform_*` 语义接口/白名单）、`soc/sm8150/clock-rpmh`（GCC UFS/USB/CPUSS enable/rate、RPMh CXO/CXO_A 资源投票与 cmd-db 查找）与 `soc/sm8150/charger-fg`（PM8150B SMB5 USBIN/ICL/充电/APSD 状态读取、最小输入策略、白名单控制写与 FG gen4 状态/MSOC/VBATT/IBATT/温度换算，T-M2-08）；T-M1-24 真机后端：SPMI PMIC arbiter v5 MMIO 传输/trigger 回调与 GCC MMIO/RPMh RSC/TCS/cmd-db 后端
- **依赖**：core-kernel
- **已归档证据**：主机测试：`protocol/power-policy`（`power_policy_host` + `tests/test_power_policy.py`，验收 `3e4849b`）、`soc/sm8150/platform`（`sm8150_platform_host` + `tests/test_platform_driver.py` 9 项含 mutation，验收 `32d5319`）、`soc/sm8150/clock-rpmh`（`sm8150_clock_rpmh_host` + `tests/test_clock_rpmh_driver.py` 14 项含 6 个 mutation，验收 `57317fe`）与 `soc/sm8150/charger-fg`（`sm8150_charger_fg_host` + `tests/test_charger_fg.py` 24 项含 12 个 mutation，实现完成待主控验收）；kernel CI run `52292824571` 成功：`kernel.macho` sha256 `fd7b4df8…`，含 4 个模块 marker；T-M1-24 新增 `sm8150_platform_backend_host`/`sm8150_clock_rpmh_backend_host` + `tests/test_kernel_boot_glue.py`（含 mutation），本地 arm64e `-mkernel` 对象编译通过，kernel CI run `52438770108` 成功（`kernel.macho` sha256 `9083dda5…`，9 个模块 marker 全部命中）；`board.toml [power]` 来源化 SMB5/FG 事实（pinned raphael-dts vendor qcom 驱动，mainline v6.12 无 smb5/fg-gen4）；无真机 SMB5/FG/充电/电量计证据
- **下一步**：M1：T-M1-16 真机验证 SPMI arbiter/RPMh RSC/PON/RTC/GCC 时钟；T-M2-16/后续：实现 PM8150B SPMI/VADC/IMA/IRQ 胶水并真机验证 SMB5/FG 读取与最小输入策略（充电曲线/温控/校准留 M4）

## 跨模块与里程碑进展记录

- 相关里程碑任务卡索引见 [`docs/TASKS.md`](../TASKS.md) 与 `docs/tasks/`；涉及本领域的 T-M1/T-M2 详细实现说明与 RAM 重试记录原样归档在 [`history-notes.md`](history-notes.md)（可用 `platform` 或相关任务 ID 检索），完整历史状态见 [`docs/archive/status-2026-12.md`](../archive/status-2026-12.md)。

## 原总表行原文

```text
| `platform` | porting | SM8150 时钟/RPMh/SPMI/TLMM、PON/按键/RTC/电量计/充电、重启/关机语义；可移植策略 `protocol/power-policy`、最小驱动 `soc/sm8150/platform`（SPMI/PMIC/PON/RTC、`platform_*` 语义接口/白名单）、`soc/sm8150/clock-rpmh`（GCC UFS/USB/CPUSS enable/rate、RPMh CXO/CXO_A 资源投票与 cmd-db 查找）与 `soc/sm8150/charger-fg`（PM8150B SMB5 USBIN/ICL/充电/APSD 状态读取、最小输入策略、白名单控制写与 FG gen4 状态/MSOC/VBATT/IBATT/温度换算，T-M2-08）；T-M1-24 真机后端：SPMI PMIC arbiter v5 MMIO 传输/trigger 回调与 GCC MMIO/RPMh RSC/TCS/cmd-db 后端 | core-kernel | 主机测试：`protocol/power-policy`（`power_policy_host` + `tests/test_power_policy.py`，验收 `3e4849b`）、`soc/sm8150/platform`（`sm8150_platform_host` + `tests/test_platform_driver.py` 9 项含 mutation，验收 `32d5319`）、`soc/sm8150/clock-rpmh`（`sm8150_clock_rpmh_host` + `tests/test_clock_rpmh_driver.py` 14 项含 6 个 mutation，验收 `57317fe`）与 `soc/sm8150/charger-fg`（`sm8150_charger_fg_host` + `tests/test_charger_fg.py` 24 项含 12 个 mutation，实现完成待主控验收）；kernel CI run `52292824571` 成功：`kernel.macho` sha256 `fd7b4df8…`，含 4 个模块 marker；T-M1-24 新增 `sm8150_platform_backend_host`/`sm8150_clock_rpmh_backend_host` + `tests/test_kernel_boot_glue.py`（含 mutation），本地 arm64e `-mkernel` 对象编译通过，kernel CI run `52438770108` 成功（`kernel.macho` sha256 `9083dda5…`，9 个模块 marker 全部命中）；`board.toml [power]` 来源化 SMB5/FG 事实（pinned raphael-dts vendor qcom 驱动，mainline v6.12 无 smb5/fg-gen4）；无真机 SMB5/FG/充电/电量计证据 | M1：T-M1-16 真机验证 SPMI arbiter/RPMh RSC/PON/RTC/GCC 时钟；T-M2-16/后续：实现 PM8150B SPMI/VADC/IMA/IRQ 胶水并真机验证 SMB5/FG 读取与最小输入策略（充电曲线/温控/校准留 M4） |
```
